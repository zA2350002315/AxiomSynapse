/* SynapseAgent 前端 e2e 回归测试（Playwright + 已装 chromium）
 * 覆盖今天修过的 6 类 bug：
 *   A. 气泡空回复           -> 发消息后断言气泡有非空内容
 *   B. tab 切换 hidden 漏项 -> 断言每个 pane 可见（无 hidden class / display != none）
 *   C. 会话删除（confirm 沙箱）-> 删除弹确认层 -> 确认后会话数减少
 *   D. 工具组开关真实生效    -> 切开关后 /api/tools active_groups 真实变化
 *   E. 轨迹面板 undefined    -> 轨迹 HTML 不含 "undefined"
 *   F. 运行时 JS 错误        -> console/pageerror 收集，断言无错误
 * 失败 exit 1；成功输出 PASS 汇总。
 */
const { chromium } = require("C:/Users/Administrator/.workbuddy/binaries/node/versions/22.22.2/node_modules/@playwright/mcp/node_modules/playwright");

const BASE = "http://127.0.0.1:8765";
const results = [];
let errors = [];

function check(name, ok, detail) {
  results.push({ name, ok, detail: detail || "" });
  console.log(`${ok ? "PASS" : "FAIL"} | ${name}${detail ? " | " + detail : ""}`);
}

(async () => {
  const browser = await chromium.launch({ headless: true, args: ["--no-proxy-server", "--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.on("console", m => { if (m.type() === "error") errors.push("console: " + m.text().slice(0, 120)); });
  page.on("pageerror", e => errors.push("pageerror: " + String(e).slice(0, 160)));

  await page.goto(BASE + "/", { waitUntil: "domcontentloaded", timeout: 20000 });
  await page.waitForTimeout(1000);

  /* ---------- A + E + F：发消息，验证气泡/轨迹/无报错 ---------- */
  const msgCountBefore = await page.evaluate(() => document.querySelectorAll(".msg").length);
  await page.evaluate(() => { document.getElementById("msgInput").value = "用一句话介绍你自己"; });
  await page.click("#sendBtn");
  // 等待流式完成：最后一条 bot 消息出现且无流式光标
  let bubbleText = "";
  const t0 = Date.now();
  while (Date.now() - t0 < 60000) {
    bubbleText = await page.evaluate(() => {
      const bots = document.querySelectorAll(".msg.bot");
      const last = bots[bots.length - 1];
      if (!last) return "";
      const txt = (last.querySelector(".bubble") || last).textContent || "";
      const streaming = !!last.querySelector(".s-caret");
      return streaming ? "" : txt.trim();
    });
    if (bubbleText) break;
    await page.waitForTimeout(800);
  }
  const msgCountAfter = await page.evaluate(() => document.querySelectorAll(".msg").length);
  check("A. 气泡非空", msgCountAfter > msgCountBefore && bubbleText.length > 0,
    `msgs ${msgCountBefore}->${msgCountAfter}, bubble "${bubbleText.slice(0, 40)}"`);

  const traceHtml = await page.evaluate(() => {
    const el = document.getElementById("tracePanel") || document.querySelector(".tp-list, [id*=trace]");
    return el ? el.innerHTML : "";
  });
  check("E. 轨迹无 undefined", !traceHtml.includes("undefined"), `trace ${traceHtml.length}B`);

  /* ---------- B：设置 5 个 tab 的 pane 全部可见 ---------- */
  await page.evaluate(() => window.openSettings());
  await page.waitForTimeout(400);
  const tabResults = [];
  for (const tab of ["groups", "workers", "model", "session", "about"]) {
    await page.evaluate(t => window.switchTab(t), tab);
    await page.waitForTimeout(150);
    const vis = await page.evaluate(t => {
      const pane = document.getElementById("pane-" + t);
      if (!pane) return { exists: false };
      return { exists: true, hidden: pane.classList.contains("hidden"), display: getComputedStyle(pane).display };
    }, tab);
    tabResults.push(`${tab}=${vis.exists && !vis.hidden && vis.display !== "none" ? "OK" : "HIDDEN"}`);
  }
  check("B. 5 tab pane 全部可见", tabResults.every(r => r.endsWith("OK")), tabResults.join(" "));
  await page.evaluate(() => window.closeSettings());

  /* ---------- C：删除会话 -> 确认弹层 -> 确认 -> 会话减少 ---------- */
  const sBefore = await page.evaluate(() => document.querySelectorAll(".session").length);
  await page.evaluate(() => { const el = document.querySelector(".session .s-del"); if (el) el.click(); });
  await page.waitForTimeout(300);
  const confirmShown = await page.evaluate(() => document.getElementById("confirmMask").classList.contains("show"));
  await page.evaluate(() => window.confirmYes());
  await page.waitForTimeout(400);
  const sAfter = await page.evaluate(() => document.querySelectorAll(".session").length);
  check("C. 删除会话生效", confirmShown && sAfter < sBefore, `confirm=${confirmShown}, sessions ${sBefore}->${sAfter}`);

  /* ---------- D：工具组开关真实生效（单组切换） ---------- */
  await page.evaluate(() => window.openSettings());
  await page.waitForTimeout(300);
  await page.evaluate(() => window.switchTab("groups"));
  await page.waitForTimeout(300);
  const before = await page.evaluate(async () => {
    const r = await fetch("/api/tools"); const d = await r.json(); return d.active_groups;
  });
  await page.evaluate(() => window.toggleGroup("browser"));  // 全量 -> 白名单[browser]
  await page.waitForTimeout(600);
  const after = await page.evaluate(async () => {
    const r = await fetch("/api/tools"); const d = await r.json(); return d.active_groups;
  });
  await page.evaluate(() => window.toggleGroup("browser"));  // 还原 -> 测试前状态
  await page.waitForTimeout(600);
  const restored = await page.evaluate(async () => {
    const r = await fetch("/api/tools"); const d = await r.json(); return d.active_groups;
  });
  // 强制还原 server 默认（filesystem+tavily）：防止测试把全局配置留在漂移状态
  // （曾因此导致 83 工具全量注入、每轮 prompt ~15k tokens，7 轮任务烧 115k）
  await page.evaluate(async () => {
    await fetch("/api/groups", { method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({ groups: ["filesystem", "tavily"] }) });
  });
  await page.waitForTimeout(400);
  check("D. 工具组开关真实生效", JSON.stringify(before) !== JSON.stringify(after) && JSON.stringify(before) === JSON.stringify(restored),
    `groups ${JSON.stringify(before)} -> ${JSON.stringify(after)} -> ${JSON.stringify(restored)}`);
  await page.evaluate(() => window.closeSettings());

  /* ---------- F：无 JS 运行时错误（过滤 favicon 噪声） ---------- */
  const realErrs = errors.filter(e => !/favicon/i.test(e));
  check("F. 无 JS 运行时错误", realErrs.length === 0, realErrs.slice(0, 3).join(" ;; "));

  await browser.close();

  const failed = results.filter(r => !r.ok);
  console.log(`\n===== e2e: ${results.length - failed.length}/${results.length} PASS =====`);
  process.exit(failed.length ? 1 : 0);
})().catch(e => { console.error("E2E CRASH:", e); process.exit(2); });

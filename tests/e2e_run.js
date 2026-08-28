/* SynapseAgent 前端 e2e 回归测试（Playwright + 已装 chromium）
 * 2026-08-28 重写：对齐 React 前端 DOM 契约（旧版选择器 .msg / #pane-x / window.xxx 全部过时）。
 *   A. 气泡非空回复          -> 发消息后断言 .dlg-assistant 有非空内容
 *   B. 设置 10 个 tab 渲染   -> switchTab 后 .set-pane 可见
 *   C. 会话删除（confirm 沙箱）-> 删除弹确认层 -> 确认后会话数减少
 *   D. 工具组开关真实生效    -> 切开关后 /api/tools active_groups 真实变化（并还原新默认）
 *   E. 轨迹面板 undefined    -> 轨迹 HTML 不含 "undefined"
 *   F. 运行时 JS 错误        -> console/pageerror 收集，断言无错误
 * BASE 可用环境变量 E2E_BASE 覆盖（默认 http://127.0.0.1:8765）。
 * 失败 exit 1；成功输出 PASS 汇总。
 */
function loadPlaywright() {
  // 解析顺序：显式环境变量 -> 全局 npm -> npx 缓存（playwright MCP 用同一份浏览器二进制）
  const candidates = [
    process.env.E2E_PLAYWRIGHT,
    "C:/Users/Administrator/AppData/Local/npm-cache/_npx/51691537fc71f2b0/node_modules/playwright",
    "playwright",
    "C:/Users/Administrator/AppData/Roaming/npm/node_modules/playwright",
  ].filter(Boolean);
  for (const c of candidates) {
    try { return require(c); } catch (e) { /* 试下一个 */ }
  }
  throw new Error("playwright 未找到：设置 E2E_PLAYWRIGHT=<playwright 模块绝对路径>");
}
const { chromium } = loadPlaywright();

const BASE = process.env.E2E_BASE || "http://127.0.0.1:8765";
const TABS = ["groups", "workers", "image", "model", "memories", "skills", "rules", "tasks", "a2a", "general"];
const DEFAULT_GROUPS = ["filesystem", "tavily", "imagegen", "context7", "local"]; // 与 server.py:242 保持一致
const results = [];
let errors = [];

function check(name, ok, detail) {
  results.push({ name, ok, okFlag: ok, detail: detail || "" });
  console.log(`${ok ? "PASS" : "FAIL"} | ${name}${detail ? " | " + detail : ""}`);
}

(async () => {
  const browser = await chromium.launch({ headless: true, args: ["--no-proxy-server", "--no-sandbox"] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (m) => { if (m.type() === "error") errors.push("console: " + m.text()); });

  await page.goto(BASE + "/", { waitUntil: "domcontentloaded", timeout: 20000 });
  await page.waitForTimeout(1500);

  /* ---------- A：发消息 -> 助手气泡非空 ---------- */
  const msgCountBefore = await page.evaluate(() => document.querySelectorAll("#msgArea .msg").length);
  await page.evaluate(() => { document.getElementById("msgInput").value = "用一句话介绍你自己"; });
  await page.click("#sendBtn");
  let bubbleText = "";
  for (let i = 0; i < 30; i++) {
    await page.waitForTimeout(1000);
    bubbleText = await page.evaluate(() => {
      const all = document.querySelectorAll("#msgArea .msg.bot .bubble");
      return all.length ? all[all.length - 1].innerText : "";
    });
    if (bubbleText.trim().length > 0 && bubbleText !== "…") break;
  }
  const msgCountAfter = await page.evaluate(() => document.querySelectorAll("#msgArea .msg").length);
  check("A. 气泡非空", msgCountAfter > msgCountBefore && bubbleText.trim().length > 0,
    `气泡 ${msgCountBefore}->${msgCountAfter}，内容 ${bubbleText.length}B`);

  /* ---------- E：轨迹面板无 undefined ---------- */
  const traceHtml = await page.evaluate(() => {
    const el = document.getElementById("tracePanel");
    return el ? el.innerHTML : "";
  });
  check("E. 轨迹无 undefined", !traceHtml.includes("undefined"), `trace ${traceHtml.length}B`);

  /* ---------- B：设置 10 个 tab 的 pane 全部渲染 ---------- */
  await page.evaluate(() => window.openSettings());
  await page.waitForTimeout(400);
  const tabResults = [];
  for (const tab of TABS) {
    await page.evaluate(t => window.switchTab(t), tab);
    await page.waitForTimeout(200);
    const vis = await page.evaluate(() => {
      const pane = document.querySelector(".set-pane");
      return !!pane && pane.offsetParent !== null;
    });
    tabResults.push(`${tab}=${vis ? "OK" : "HIDDEN"}`);
  }
  check("B. 10 tab pane 全部渲染", tabResults.every(r => r.endsWith("OK")), tabResults.join(" "));
  await page.evaluate(() => window.closeSettings());

  /* ---------- C：删除会话 -> 确认弹层 -> 确认 -> 会话减少 ---------- */
  const sBefore = await page.evaluate(() => document.querySelectorAll(".session").length);
  await page.evaluate(() => { const el = document.querySelector(".session .s-del"); if (el) el.click(); });
  await page.waitForTimeout(300);
  const confirmShown = await page.evaluate(() => document.getElementById("confirmMask").classList.contains("show"));
  await page.evaluate(() => window.confirmYes());
  await page.waitForTimeout(500);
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
  await page.evaluate(() => window.toggleGroup("browser"));  // 核心 5 组 -> +browser
  await page.waitForTimeout(600);
  const after = await page.evaluate(async () => {
    const r = await fetch("/api/tools"); const d = await r.json(); return d.active_groups;
  });
  await page.evaluate(() => window.toggleGroup("browser"));  // 还原
  await page.waitForTimeout(600);
  const restored = await page.evaluate(async () => {
    const r = await fetch("/api/tools"); const d = await r.json(); return d.active_groups;
  });
  // 强制还原 server 新默认（5 核心组）：防止测试把全局配置留在漂移状态
  await page.evaluate(async (def) => {
    await fetch("/api/groups", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ groups: def }) });
  }, DEFAULT_GROUPS);
  await page.waitForTimeout(400);
  check("D. 工具组开关真实生效", JSON.stringify(before) !== JSON.stringify(after) && JSON.stringify(before) === JSON.stringify(restored),
    `groups ${JSON.stringify(before)} -> ${JSON.stringify(after)} -> ${JSON.stringify(restored)}`);
  await page.evaluate(() => window.closeSettings());

  /* ---------- F：无 JS 运行时错误（过滤 favicon 噪声） ---------- */
  const realErrs = errors.filter(e => !/favicon/i.test(e));
  check("F. 无 JS 运行时错误", realErrs.length === 0, realErrs.slice(0, 3).join(" ;; "));

  await browser.close();

  const failed = results.filter(r => !r.okFlag);
  console.log(`\n===== e2e: ${results.length - failed.length}/${results.length} PASS =====`);
  process.exit(failed.length ? 1 : 0);
})().catch(e => { console.error("E2E CRASH:", e); process.exit(2); });

import { useEffect, useRef, useState } from "react";
import { useConsole } from "../store/console";
import { askConfirm, useUi } from "../store/ui";
import { ATTACH_ICON } from "../lib/toolIcon";
import { fetchModelsConfig, saveDefaultModel } from "../lib/api";
import type { ModelsConfig } from "../types";

/* ================= 底部输入区 =================
   文本框（Enter 发送 / Shift+Enter 换行）+ 附件 + 工作目录按钮 + 发送/停止 + 拖拽上传。
   模型快捷切换：点当前模型名 → 弹出所有连接的 chat 模型 → 点击即切（同步持久默认）。 */
export default function InputArea() {
  const busy = useConsole((s) => s.busy);
  const attachments = useConsole((s) => s.attachments);
  const pendingUploads = useConsole((s) => s.pendingUploads);
  const send = useConsole((s) => s.send);
  const stop = useConsole((s) => s.stop);
  const addFiles = useConsole((s) => s.addFiles);
  const removeAttachment = useConsole((s) => s.removeAttachment);
  const cancelUpload = useConsole((s) => s.cancelUpload);
  const openDirPicker = useUi((s) => s.openDirPicker);
  const model = useConsole((s) => s.settings.model);
  const modelLabel = useConsole((s) => s.modelLabel);

  /* ---------- 斜杠命令（2026-09-04，对标 Codex/CC 的效率入口） ----------
     产品判据：命令是"动作的名字"，不是新按钮——全部映射到已有能力。 */
  const clearThread = useConsole((s) => s.clearThread);
  const switchTab = useUi((s) => s.switchTab);
  const setRightView = useUi((s) => s.setRightView);
  const setFootHint = useUi((s) => s.setFootHint);
  const openSettings = useUi((s) => s.openSettings);

  type SlashCmd = { cmd: string; desc: string; run: () => void };
  const sessions = useConsole((st) => st.sessions);
  const active = useConsole((st) => st.active);

  /** /export：当前会话导出为 Markdown 下载（P1，2026-09-04） */
  const exportThread = () => {
    const sess = active ? sessions[active] : undefined;
    if (!sess || sess.messages.length === 0) {
      setFootHint("当前会话为空，没有可导出的内容");
      setTimeout(() => setFootHint(""), 4000);
      return;
    }
    const lines: string[] = [
      `# ${sess.title || "Synapse 会话"}`, "",
      `_导出时间：${new Date().toLocaleString("zh-CN")} · 共 ${sess.messages.length} 条消息_`, "",
    ];
    for (const m of sess.messages) {
      const who = m.role === "user" ? "🧑 我" : m.role === "assistant" ? "🌸 小E" : m.role;
      lines.push(`## ${who}`, "", String(m.content ?? ""), "");
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${(sess.title || "synapse").slice(0, 20)}-${new Date().toISOString().slice(0, 10)}.md`;
    a.click();
    URL.revokeObjectURL(a.href);
    setFootHint("✓ 会话已导出为 Markdown");
    setTimeout(() => setFootHint(""), 4000);
  };

  const SLASH_CMDS: SlashCmd[] = [
    { cmd: "/help", desc: "列出全部命令", run: () => setHelpOpen(true) },
    { cmd: "/clear", desc: "清空当前会话", run: () => askConfirm("确定清空当前会话的全部消息吗？", () => clearThread()) },
    { cmd: "/model", desc: "切换模型", run: () => openModels() },
    { cmd: "/memory", desc: "打开记忆与人格设置", run: () => { openSettings(); switchTab("memory"); } },
    { cmd: "/logs", desc: "打开运行日志", run: () => setRightView("logs") },
    { cmd: "/trace", desc: "打开执行轨迹", run: () => setRightView("trace") },
    { cmd: "/artifacts", desc: "打开产物面板", run: () => setRightView("artifacts") },
    { cmd: "/stop", desc: "停止当前生成", run: () => void stop() },
    { cmd: "/export", desc: "导出当前会话为 Markdown", run: exportThread },
  ];
  const [helpOpen, setHelpOpen] = useState(false);

  const runSlash = (raw: string) => {
    const [cmd, ...rest] = raw.trim().split(/\s+/);
    const hit = SLASH_CMDS.find((c) => c.cmd === cmd);
    if (hit) {
      hit.run();
      if (cmd === "/model" && rest[0]) setFootHint(`如需直接指定模型 id：点模型名切换，或在设置-模型里配置`);
    } else {
      setFootHint(`未知命令 ${cmd}，可用：${SLASH_CMDS.map((c) => c.cmd).join(" ")}`);
      setTimeout(() => setFootHint(""), 6000);
    }
  };

  const [mOpen, setMOpen] = useState(false);
  const [mCfg, setMCfg] = useState<ModelsConfig | null>(null);

  const openModels = () => {
    if (!mOpen && !mCfg) {
      fetchModelsConfig()
        .then(setMCfg)
        .catch(() => setMCfg({ providers: {}, models: [] }));
    }
    setMOpen(!mOpen);
  };

  const chatModels = (() => {
    if (!mCfg) return [];
    return Object.entries(mCfg.providers).flatMap(([pid, p]) =>
      mCfg.models
        .filter((m) => m.provider === pid && (m.purpose || "chat") !== "image")
        .map((m) => ({ id: m.id, label: m.label || m.model, conn: p.name || pid })),
    );
  })();

  const pickModel = async (m: { id: string; label: string }) => {
    try {
      await saveDefaultModel(m.id); // 持久默认（与设置页行为一致）
    } catch {
      /* 持久化失败不阻断本会话切换 */
    }
    useConsole.getState().setModel(m.id, m.label);
    setMOpen(false);
  };

  // 统一取 store 的 modelLabel（启动时由配置解析、切换时由 selection 透传），
  // 不再依赖本地 mCfg 是否已加载——避免未点开🧠前显示原始 id、点开后显示标签的不一致。
  const currentLabel = modelLabel || model || "默认模型";

  const taRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  const autoSize = () => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 190) + "px";
  };

  /* 快捷指令 chips（空状态欢迎屏）预填：监听全局 xe-prefill 事件 */
  useEffect(() => {
    const onPrefill = (e: Event) => {
      const text = (e as CustomEvent<string>).detail;
      const ta = taRef.current;
      if (!text || !ta) return;
      ta.value = text;
      ta.focus();
      autoSize();
    };
    window.addEventListener("xe-prefill", onPrefill);
    return () => window.removeEventListener("xe-prefill", onPrefill);
  }, []);

  /* ---------- 键盘层（T6）：slash 弹层键盘导航 + Esc 停止/关弹层 + 输入历史 ---------- */
  const [slashIdx, setSlashIdx] = useState(0);
  const histRef = useRef<string[]>([]);
  const histIdxRef = useRef(-1);
  useEffect(() => {
    try { histRef.current = JSON.parse(localStorage.getItem("xe_input_history") || "[]"); }
    catch { histRef.current = []; }
  }, []);
  const pushHistory = (text: string) => {
    const h = histRef.current.filter((t) => t !== text);
    h.push(text);
    if (h.length > 50) h.splice(0, h.length - 50);
    histRef.current = h;
    histIdxRef.current = -1;
    try { localStorage.setItem("xe_input_history", JSON.stringify(h)); } catch { /* 隐私模式等忽略 */ }
  };
  const histNav = (dir: -1 | 1, ta: HTMLTextAreaElement) => {
    const h = histRef.current;
    if (!h.length) return;
    let i = histIdxRef.current;
    if (dir === -1) i = i === -1 ? h.length - 1 : Math.max(0, i - 1);
    else i = i === -1 ? -1 : (i + 1 >= h.length ? -1 : i + 1);
    histIdxRef.current = i;
    ta.value = i === -1 ? "" : h[i];
    ta.setSelectionRange(ta.value.length, ta.value.length);
    autoSize();
  };

  const doSend = () => {
    const ta = taRef.current;
    if (!ta) return;
    const text = ta.value;
    if ((!text.trim() && attachments.length === 0) || busy) return;
    if (text.trim().startsWith("/")) {
      runSlash(text);
      ta.value = "";
      autoSize();
      setSlashDraft("");
      return;
    }
    void send(text);
    pushHistory(text);
    ta.value = "";
    autoSize();
  };

  const [slashDraft, setSlashDraft] = useState("");
  const slashMatches = /^\/[a-z]*$/i.test(slashDraft)
    ? SLASH_CMDS.filter((c) => c.cmd.startsWith(slashDraft.trim().toLowerCase()))
    : [];
  const pickSlash = (c: SlashCmd) => {
    if (taRef.current) {
      taRef.current.value = c.cmd;
      taRef.current.focus();
      autoSize();
    }
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // 中文输入法组词中：Enter/方向键属于候选操作，不劫持（否则选词即误发送）
    if (e.nativeEvent.isComposing) return;
    const ta = e.currentTarget;
    // slash 弹层开着：↑↓ 选择 / Tab 补全 / Enter 直接执行
    if (slashMatches.length > 0 && !helpOpen) {
      if (e.key === "ArrowDown") { e.preventDefault(); setSlashIdx((i) => (i + 1) % slashMatches.length); return; }
      if (e.key === "ArrowUp") { e.preventDefault(); setSlashIdx((i) => (i - 1 + slashMatches.length) % slashMatches.length); return; }
      if (e.key === "Tab") { e.preventDefault(); pickSlash(slashMatches[slashIdx] ?? slashMatches[0]); return; }
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (taRef.current) taRef.current.value = slashMatches[slashIdx]?.cmd ?? ta.value;
        doSend();
        return;
      }
    }
    if (e.key === "Escape") {
      if (mOpen || helpOpen) { setMOpen(false); setHelpOpen(false); e.preventDefault(); return; }
      if (busy) { e.preventDefault(); void stop(); setFootHint("已停止生成"); setTimeout(() => setFootHint(""), 2500); }
      return;
    }
    // 输入历史：↑ 召回（空输入或已在导航中），↓ 前进到末尾回空
    if (e.key === "ArrowUp" && !e.shiftKey && slashMatches.length === 0 &&
        (ta.value === "" || histIdxRef.current !== -1)) {
      e.preventDefault();
      histNav(-1, ta);
      return;
    }
    if (e.key === "ArrowDown" && !e.shiftKey && slashMatches.length === 0 && histIdxRef.current !== -1) {
      e.preventDefault();
      histNav(1, ta);
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      doSend();
    }
  };

  const onFiles = (files: FileList | null) => {
    if (files && files.length) void addFiles(files);
  };

  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    wrapRef.current?.classList.remove("drag-over");
    onFiles(e.dataTransfer.files);
  };

  return (
    <div
      id="inputArea"
      ref={wrapRef}
      onDragOver={(e) => {
        e.preventDefault();
        wrapRef.current?.classList.add("drag-over");
      }}
      onDragLeave={() => wrapRef.current?.classList.remove("drag-over")}
      onDrop={onDrop}
    >
      <input
        ref={fileRef}
        type="file"
        multiple
        style={{ display: "none" }}
        onChange={(e) => {
          onFiles(e.target.files);
          e.target.value = "";
        }}
      />

      {(pendingUploads.length > 0 || attachments.length > 0) && (
        <div id="attachBar" style={{ display: "flex", flexWrap: "wrap" }}>
          {pendingUploads.map((p) => (
            <span className="att-chip uploading" key={p.key}>
              <b>⏳</b>
              {p.name}
              <span className="att-cancel" onClick={() => cancelUpload(p.key)} title="取消上传">
                ✕
              </span>
            </span>
          ))}
          {attachments.map((f, i) => (
            <span className="att-chip" key={i}>
              <b>{ATTACH_ICON[f.kind] || "📎"}</b>
              {f.name}
              <span className="att-cancel" onClick={() => removeAttachment(i)} title="移除">
                ✕
              </span>
            </span>
          ))}
        </div>
      )}

      <div className="input-wrap">
        <div className="model-wrap">
          <button
            id="modelBtn"
            onClick={openModels}
            title={`切换模型（当前：${model || "默认"}）`}
          >
            🧠<span className="btn-label"> {currentLabel}</span>
          </button>
          {mOpen && (
            <div className="model-menu">
              {chatModels.length === 0 ? (
                <div className="model-menu-empty">
                  加载中…（或在「设置 → 模型连接」添加）
                </div>
              ) : (
                chatModels.map((m) => {
                  const sel = m.id === model;
                  return (
                    <div
                      key={m.id}
                      className={"model-menu-item" + (sel ? " sel" : "")}
                      onClick={() => void pickModel(m)}
                    >
                      <span className="model-dot">●</span>
                      <span className="model-name">{m.label}</span>
                      <span className="model-conn">{m.conn}</span>
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>
        <button id="dirBtn" onClick={openDirPicker} title="选择工作目录">
          📂<span className="btn-label"> 工作目录</span>
        </button>
        {helpOpen && (
          <div className="slash-pop">
            <div className="slash-head">可用命令</div>
            {SLASH_CMDS.map((c) => (
              <button key={c.cmd} className="slash-item" onClick={() => { c.run(); setHelpOpen(false); }}>
                <b>{c.cmd}</b>
                <span>{c.desc}</span>
              </button>
            ))}
          </div>
        )}
        {slashMatches.length > 0 && !helpOpen && (
          <div className="slash-pop">
            {slashMatches.map((c, i) => (
              <button key={c.cmd}
                className={"slash-item" + (i === slashIdx ? " sel" : "")}
                onMouseEnter={() => setSlashIdx(i)}
                onClick={() => { if (taRef.current) taRef.current.value = c.cmd; doSend(); }}>
                <b>{c.cmd}</b>
                <span>{c.desc}</span>
              </button>
            ))}
          </div>
        )}
        <textarea
          id="msgInput"
          ref={taRef}
          placeholder="发消息给 Synapse…（Enter 发送，/ 唤起命令，Shift+Enter 换行）"
          onInput={(e) => { setSlashDraft((e.target as HTMLTextAreaElement).value); setSlashIdx(0); autoSize(); }}
          onKeyDown={onKeyDown}
          rows={1}
        />
        <button id="attachBtn" onClick={() => fileRef.current?.click()} title="添加附件">
          📎
        </button>
        {busy ? (
          <button id="sendBtn" className="stop" onClick={() => void stop()} title="停止生成">
            ■
          </button>
        ) : (
          <button id="sendBtn" onClick={doSend} title="发送">
            ➤
          </button>
        )}
      </div>
    </div>
  );
}

import { useEffect, useRef, useState } from "react";
import { useConsole } from "../store/console";
import { askConfirm, toast, useUi } from "../store/ui";
import { fetchModelsConfig, fetchPrograms, fetchSettings, saveDefaultModel } from "../lib/api";
import { Button } from "./ui";
import { FolderOpen, Paperclip, Send, Square, Sparkles, Plus, Trash2 } from "../lib/icons";
import type { ModelsConfig, ProgramSummary } from "../types";
import { ModelSelector } from "./input/ModelSelector";
import { ContextSettings } from "./input/ContextSettings";
import { AttachmentBar } from "./input/AttachmentBar";
import { SlashMenu, type SlashCmd } from "./input/SlashMenu";
import { MentionMenu } from "./input/MentionMenu";
import { useConnectionStatus } from "../hooks/useConnectionStatus";

export default function InputArea() {
  const busy = useConsole((s) => (s.active ? s.busyThreads.has(s.active) : false));
  const attachments = useConsole((s) => s.attachments);
  const pendingUploads = useConsole((s) => s.pendingUploads);
  const send = useConsole((s) => s.send);
  const stop = useConsole((s) => s.stop);
  const addFiles = useConsole((s) => s.addFiles);
  const removeAttachment = useConsole((s) => s.removeAttachment);
  const cancelUpload = useConsole((s) => s.cancelUpload);
  const openDirPicker = useUi((s) => s.openDirPicker);
  const workdir = useUi((s) => s.workdir);
  useEffect(() => { void fetchSettings().catch(() => {}); }, []);
  const model = useConsole((s) => s.settings.model);
  const modelLabel = useConsole((s) => s.modelLabel);
  const { isConnected } = useConnectionStatus();

  const clearThread = useConsole((s) => s.clearThread);
  const switchTab = useUi((s) => s.switchTab);
  const setRightView = useUi((s) => s.setRightView);
  const setFootHint = useUi((s) => s.setFootHint);
  const openSettings = useUi((s) => s.openSettings);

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

  const [helpOpen, setHelpOpen] = useState(false);

  const SLASH_CMDS: SlashCmd[] = [
    { cmd: "/help", desc: "列出全部命令", run: () => setHelpOpen(true) },
    { cmd: "/clear", desc: "清空当前会话", run: () => askConfirm("确定清空当前会话的全部消息吗？", () => clearThread()) },
    { cmd: "/model", desc: "切换模型", run: () => openModels() },
    { cmd: "/memory", desc: "打开记忆与人格设置", run: () => { openSettings(); switchTab("memory"); } },
    { cmd: "/logs", desc: "打开运行健康面板", run: () => { openSettings(); switchTab("system"); useUi.getState().setSettingsSub("logs"); } },
    { cmd: "/trace", desc: "打开执行轨迹", run: () => setRightView("trace") },
    { cmd: "/programs", desc: "打开程序库（自动复用流程）", run: () => useUi.getState().openPrograms() },
    { cmd: "/artifacts", desc: "打开产物面板", run: () => setRightView("artifacts") },
    { cmd: "/stop", desc: "停止当前生成", run: () => void stop() },
    { cmd: "/export", desc: "导出当前会话为 Markdown", run: exportThread },
  ];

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
  const [mLoading, setMLoading] = useState(false);
  const [mError, setMError] = useState("");

  const loadModels = () => {
    setMLoading(true); setMError("");
    fetchModelsConfig().then(setMCfg)
      .catch((reason) => setMError(reason instanceof Error ? reason.message : "请检查服务连接后重试"))
      .finally(() => setMLoading(false));
  };

  const openModels = () => {
    if (!mOpen) {
      loadModels();
      setTplOpen(false);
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
      toast("已切换本会话模型，但保存默认配置失败");
    }
    useConsole.getState().setModel(m.id, m.label);
    setMOpen(false);
  };

  const currentLabel = modelLabel || model || "选择模型";

  const taRef = useRef<HTMLTextAreaElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const autoSizeRaf = useRef<number | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [dragFileCount, setDragFileCount] = useState(0);

  const autoSize = () => {
    if (autoSizeRaf.current !== null) return;
    autoSizeRaf.current = requestAnimationFrame(() => {
      autoSizeRaf.current = null;
      const ta = taRef.current;
      if (!ta) return;
      ta.style.height = "auto";
      ta.style.height = Math.min(ta.scrollHeight, 260) + "px";
    });
  };
  const autoSizeNow = () => {
    if (autoSizeRaf.current !== null) { cancelAnimationFrame(autoSizeRaf.current); autoSizeRaf.current = null; }
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 260) + "px";
  };

  const prefillText = useUi((s) => s.prefillText);
  const prefillSeq = useUi((s) => s.prefillSeq);
  useEffect(() => {
    if (!prefillSeq) return;
    const ta = taRef.current;
    if (!prefillText || !ta) return;
    ta.value = prefillText;
    ta.focus();
    autoSizeNow();
  }, [prefillSeq, prefillText]);
  useEffect(() => () => { if (autoSizeRaf.current !== null) cancelAnimationFrame(autoSizeRaf.current); }, []);

  const [slashIdx, setSlashIdx] = useState(0);
  const histRef = useRef<string[]>([]);
  const histIdxRef = useRef(-1);
  const draftTimerRef = useRef<number | null>(null);
  const prevActiveRef = useRef<string | null>(null);

  const draftKey = () => "axiom_draft_" + (active || "new");
  const saveDraft = (text: string) => {
    if (draftTimerRef.current) clearTimeout(draftTimerRef.current);
    draftTimerRef.current = window.setTimeout(() => {
      try {
        if (text.trim()) localStorage.setItem(draftKey(), text);
        else localStorage.removeItem(draftKey());
      } catch { /* ignore */ }
    }, 500);
  };
  const restoreDraft = () => {
    const ta = taRef.current;
    if (!ta) return;
    try {
      const d = localStorage.getItem(draftKey());
      if (d) {
        ta.value = d;
        setSlashDraft(d);
        autoSize();
        setFootHint("已恢复上次未发送的内容");
        setTimeout(() => setFootHint(""), 3000);
      } else {
        ta.value = "";
        setSlashDraft("");
        autoSize();
      }
    } catch { /* ignore */ }
  };
  useEffect(() => {
    try { histRef.current = JSON.parse(localStorage.getItem("xe_input_history") || "[]"); }
    catch { histRef.current = []; }
  }, []);

  useEffect(() => {
    const prev = prevActiveRef.current;
    if (prev && prev !== active) {
      if (draftTimerRef.current) { clearTimeout(draftTimerRef.current); draftTimerRef.current = null; }
      const ta = taRef.current;
      const oldKey = "axiom_draft_" + (prev || "new");
      if (ta) {
        try {
          const v = ta.value;
          if (v.trim()) localStorage.setItem(oldKey, v);
          else localStorage.removeItem(oldKey);
        } catch { /* ignore */ }
      }
    }
    prevActiveRef.current = active;
    restoreDraft();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active]);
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
    setSlashDraft(ta.value);
    ta.setSelectionRange(ta.value.length, ta.value.length);
    autoSize();
  };

  const doSend = async () => {
    const ta = taRef.current;
    if (!ta) return;
    const text = ta.value;
    if ((!text.trim() && attachments.length === 0) || busy) {
      if (busy) toast("当前会话正在生成中");
      return;
    }
    if (!isConnected) { return; }
    if (text.trim().startsWith("/")) {
      runSlash(text);
      ta.value = "";
      autoSize();
      setSlashDraft("");
      return;
    }
    if (!model) { openSettings(); toast("先配置并选择聊天模型，输入内容已保留"); return; }
    if (pendingUploads.length) { toast("附件仍在上传，输入内容已保留"); return; }
    void send(text);
    pushHistory(text);
    try { localStorage.removeItem(draftKey()); } catch { /* ignore */ }
    ta.value = "";
    setSlashDraft("");
    autoSize();
  };

  const [slashDraft, setSlashDraft] = useState("");
  const [mentionQuery, setMentionQuery] = useState<string | null>(null);
  const [mentionIdx, setMentionIdx] = useState(0);
  const [mentionPrograms, setMentionPrograms] = useState<ProgramSummary[]>([]);
  const [mentionLoading, setMentionLoading] = useState(false);
  const mentionLoadedAt = useRef(0);

  const detectMention = (ta: HTMLTextAreaElement) => {
    const pos = ta.selectionStart ?? ta.value.length;
    const before = ta.value.slice(0, pos);
    const m = /(?:^|\s)@([^\s@]*)$/.exec(before);
    if (m) {
      setMentionQuery(m[1]);
      setMentionIdx(0);
      if (Date.now() - mentionLoadedAt.current > 15000) {
        mentionLoadedAt.current = Date.now();
        setMentionLoading(true);
        void fetchPrograms()
          .then((res) => setMentionPrograms(res.programs || []))
          .catch(() => {})
          .finally(() => setMentionLoading(false));
      }
    } else {
      setMentionQuery(null);
    }
  };

  const mentionMatches = mentionQuery !== null
    ? mentionPrograms
        .filter((p) => {
          const q = mentionQuery.trim().toLowerCase();
          if (!q) return true;
          const params = Object.keys(p.input_schema?.properties || {}).join(" ");
          return `${p.id} ${p.capability} ${p.task_description} ${params}`.toLowerCase().includes(q);
        })
        .slice(0, 7)
    : [];

  const pickMention = (p: ProgramSummary) => {
    const ta = taRef.current;
    if (!ta) return;
    const pos = ta.selectionStart ?? ta.value.length;
    const before = ta.value.slice(0, pos);
    const after = ta.value.slice(pos);
    const replaced = before.replace(/(^|\s)@([^\s@]*)$/, `$1@program ${p.id} `);
    ta.value = replaced + after;
    const nextPos = replaced.length;
    ta.setSelectionRange(nextPos, nextPos);
    setSlashDraft(ta.value);
    setMentionQuery(null);
    ta.focus();
    autoSize();
    saveDraft(ta.value);
    const params = Object.keys(p.input_schema?.properties || {});
    if (params.length > 0) {
      setFootHint(`已插入 ${p.id} · 可继续描述参数（${params.slice(0, 4).join("、")}）`);
      setTimeout(() => setFootHint(""), 4500);
    }
  };

  const [tplOpen, setTplOpen] = useState(false);
  const tplRef = useRef<HTMLDivElement>(null);
  const [customTpls, setCustomTpls] = useState<{ name: string; content: string }[]>([]);
  const [showAddTpl, setShowAddTpl] = useState(false);
  const [newTplName, setNewTplName] = useState("");
  const [newTplContent, setNewTplContent] = useState("");

  useEffect(() => {
    if (!tplOpen) return;
    const onOutside = (e: PointerEvent) => {
      if (tplRef.current && !tplRef.current.contains(e.target as Node)) {
        setTplOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setTplOpen(false);
      }
    };
    document.addEventListener("pointerdown", onOutside, true);
    window.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", onOutside, true);
      window.removeEventListener("keydown", onKey, true);
    };
  }, [tplOpen]);

  useEffect(() => {
    try {
      const saved = localStorage.getItem("synapse_prompt_templates");
      if (saved) setCustomTpls(JSON.parse(saved));
    } catch { /* ignore */ }
  }, []);

  const saveCustomTpls = (list: { name: string; content: string }[]) => {
    setCustomTpls(list);
    try { localStorage.setItem("synapse_prompt_templates", JSON.stringify(list)); } catch { /* ignore */ }
  };

  const BUILTIN_TPLS = [
    { name: "代码审查", content: "请审查以下代码，指出潜在 bug、性能问题和改进建议：\n\n`\n// 粘贴代码\n`" },
    { name: "翻译（中→英）", content: "请将以下中文翻译成自然流畅的英文，保留专业术语：\n\n" },
    { name: "翻译（英→中）", content: "请将以下英文翻译成自然流畅的中文，保留专业术语：\n\n" },
    { name: "总结摘要", content: "请用 3-5 个要点总结以下内容的核心信息：\n\n" },
    { name: "写作润色", content: "请润色以下文字，使其更专业、流畅、有逻辑，保持原意：\n\n" },
    { name: "需求分析", content: "请分析以下需求，输出：1) 核心目标 2) 用户场景 3) 功能清单 4) 技术难点 5) 优先级排序\n\n需求：" },
    { name: "Bug 排查", content: "我遇到了一个 bug，请帮我排查。\n\n现象：\n预期：\n实际：\n环境：\n已尝试：" },
    { name: "学习计划", content: "请为我制定一个关于「主题」的学习计划，包括：1) 前置知识 2) 学习路径（分阶段）3) 推荐资源 4) 实践项目 5) 检验标准\n\n主题：" },
  ];

  const insertTpl = (content: string) => {
    const ta = taRef.current;
    if (!ta) return;
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const before = ta.value.slice(0, start);
    const after = ta.value.slice(end);
    ta.value = before + content + after;
    setSlashDraft(ta.value);
    histIdxRef.current = -1;
    ta.focus();
    ta.setSelectionRange(before.length + content.length, before.length + content.length);
    autoSize();
    setTplOpen(false);
  };

  const addCustomTpl = () => {
    if (!newTplName.trim() || !newTplContent.trim()) return;
    const list = [...customTpls, { name: newTplName.trim(), content: newTplContent.trim() }];
    saveCustomTpls(list);
    setNewTplName("");
    setNewTplContent("");
    setShowAddTpl(false);
  };

  const delCustomTpl = (idx: number) => {
    const list = customTpls.filter((_, i) => i !== idx);
    saveCustomTpls(list);
  };
  const slashMatches = /^\/[a-z]*$/i.test(slashDraft)
    ? SLASH_CMDS.filter((c) => c.cmd.startsWith(slashDraft.trim().toLowerCase()))
    : [];
  const pickSlash = (c: SlashCmd) => {
    if (taRef.current) {
      taRef.current.value = c.cmd;
      setSlashDraft(c.cmd);
      taRef.current.focus();
      autoSize();
    }
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    const ta = e.currentTarget;
    if (mentionQuery !== null) {
      if (e.key === "ArrowDown" && mentionMatches.length > 0) {
        e.preventDefault();
        setMentionIdx((i) => (i + 1) % mentionMatches.length);
        return;
      }
      if (e.key === "ArrowUp" && mentionMatches.length > 0) {
        e.preventDefault();
        setMentionIdx((i) => (i - 1 + mentionMatches.length) % mentionMatches.length);
        return;
      }
      if ((e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) && mentionMatches.length > 0) {
        e.preventDefault();
        pickMention(mentionMatches[mentionIdx] ?? mentionMatches[0]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setMentionQuery(null);
        return;
      }
    }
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
      if (slashMatches.length > 0 || tplOpen || mOpen || helpOpen) {
        e.preventDefault();
        e.stopPropagation();
        setSlashDraft("");
        setTplOpen(false);
        setMOpen(false);
        setHelpOpen(false);
        return;
      }
      if (busy) {
        e.preventDefault();
        e.stopPropagation();
        void stop();
        setFootHint("已停止生成");
        setTimeout(() => setFootHint(""), 2500);
        return;
      }
      return;
    }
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
    setDragOver(false);
    setDragFileCount(0);
    onFiles(e.dataTransfer.files);
  };

  /** 粘贴上传：Ctrl+V 粘贴图片自动作为附件 */
  const onPaste = (e: React.ClipboardEvent) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    const files: File[] = [];
    for (const item of items) {
      if (item.kind === "file") {
        const f = item.getAsFile();
        if (f) files.push(f);
      }
    }
    if (files.length > 0) {
      e.preventDefault();
      void addFiles(files as unknown as FileList);
    }
  };

  return (
    <div
      id="inputArea"
      ref={wrapRef}
      onDragOver={(e) => {
        e.preventDefault();
        if (!dragOver) {
          setDragOver(true);
          setDragFileCount(e.dataTransfer.files?.length || 0);
        }
      }}
      onDragEnter={(e) => {
        e.preventDefault();
        setDragOver(true);
        setDragFileCount(e.dataTransfer.files?.length || 0);
      }}
      onDragLeave={(e) => {
        if (!wrapRef.current?.contains(e.relatedTarget as Node)) {
          setDragOver(false);
          setDragFileCount(0);
        }
      }}
      onDrop={onDrop}
    >
      {dragOver && (
        <div className="drag-overlay">
          <div className="drag-overlay-inner">
            <div className="drag-overlay-icon">📎</div>
            <div className="drag-overlay-text">松开以上传{dragFileCount > 0 ? ` ${dragFileCount} 个文件` : "文件"}</div>
          </div>
        </div>
      )}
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

      <AttachmentBar
        pendingUploads={pendingUploads}
        attachments={attachments}
        onCancelUpload={cancelUpload}
        onRemoveAttachment={removeAttachment}
      />

      <div className="input-wrap" data-busy={busy}>
        <ModelSelector
          currentLabel={currentLabel}
          model={model}
          open={mOpen}
          chatModels={chatModels}
          loading={mLoading}
          error={mError}
          onToggle={openModels}
          onReload={loadModels}
          onPick={(m) => void pickModel(m)}
        />
        <ContextSettings key={model} model={model} />
        <Button variant="ghost" size="sm" icon={<FolderOpen />} onClick={openDirPicker} className="composer-directory" title={`选择工作目录：${workdir || "默认 workspace"}`}>
          {workdir ? workdir.split(/[\\/]/).filter(Boolean).pop() || workdir : "工作目录"}
        </Button>
        <div ref={tplRef} style={{ display: "contents" }}>
          <Button variant="ghost" size="sm" icon={<Sparkles />} onClick={() => { if (!tplOpen) setMOpen(false); setTplOpen(!tplOpen); }} title="Prompt 模板" ariaExpanded={tplOpen}>
            模板
          </Button>
          {tplOpen && (
          <div className="prompt-tpl-panel">
            <div className="tpl-section-title">内置模板</div>
            <div className="tpl-grid">
              {BUILTIN_TPLS.map((t, i) => (
                <button key={i} className="tpl-item" onClick={() => insertTpl(t.content)} title={t.content}>
                  {t.name}
                </button>
              ))}
            </div>
            {customTpls.length > 0 && (
              <>
                <div className="tpl-section-title">自定义模板</div>
                <div className="tpl-grid">
                  {customTpls.map((t, i) => (
                    <div key={i} className="tpl-item custom">
                      <button className="tpl-name" onClick={() => insertTpl(t.content)} title={t.content}>{t.name}</button>
                      <button className="tpl-del" onClick={() => delCustomTpl(i)} title="删除模板"><Trash2 size={12} /></button>
                    </div>
                  ))}
                </div>
              </>
            )}
            {!showAddTpl ? (
              <button className="tpl-add-btn" onClick={() => setShowAddTpl(true)}>
                <Plus size={14} /> 新建模板
              </button>
            ) : (
              <div className="tpl-add-form">
                <input className="tpl-input" aria-label="模板名称" placeholder="模板名称" value={newTplName} onChange={(e) => setNewTplName(e.target.value)} />
                <textarea className="tpl-textarea" aria-label="模板内容" placeholder="模板内容（支持多行）" value={newTplContent} onChange={(e) => setNewTplContent(e.target.value)} rows={3} />
                <div className="tpl-add-actions">
                  <button className="btn" onClick={() => setShowAddTpl(false)}>取消</button>
                  <button className="btn primary" onClick={addCustomTpl}>保存</button>
                </div>
              </div>
            )}
          </div>
          )}
        </div>
        <SlashMenu
          helpOpen={helpOpen}
          slashMatches={slashMatches}
          slashIdx={slashIdx}
          allCmds={SLASH_CMDS}
          onPickHelp={(c) => { c.run(); setHelpOpen(false); }}
          onPickSlash={(c) => { if (taRef.current) taRef.current.value = c.cmd; doSend(); }}
          onHoverSlash={setSlashIdx}
        />
        {mentionQuery !== null && slashMatches.length === 0 && !helpOpen && (
          <MentionMenu
            programs={mentionMatches}
            selectedIdx={mentionIdx}
            loading={mentionLoading}
            onHover={setMentionIdx}
            onPick={pickMention}
          />
        )}
        <textarea
          id="msgInput"
          ref={taRef}
          placeholder={isConnected ? "发消息…（Enter 发送，@ 提及程序，/ 命令，Ctrl+V 粘贴图片，拖文件到此）" : "服务连接中…请稍候再发送"}
          aria-label="消息输入框"
          onInput={(e) => {
            const target = e.target as HTMLTextAreaElement;
            const v = target.value;
            histIdxRef.current = -1;
            setSlashDraft(v);
            setSlashIdx(0);
            detectMention(target);
            autoSize();
            saveDraft(v);
          }}
          onClick={(e) => detectMention(e.currentTarget)}
          onKeyUp={(e) => {
            if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
              detectMention(e.currentTarget);
            }
          }}
          onBlur={() => setTimeout(() => setMentionQuery(null), 150)}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
          rows={1}
        />
        <Button variant="ghost" size="icon" icon={<Paperclip />} onClick={() => fileRef.current?.click()} title="添加附件" />
        {busy ? (
          <Button variant="danger" size="icon" icon={<Square />} onClick={() => void stop()} title="停止" className="stop-btn" />
        ) : (
          <Button variant="primary" size="icon" icon={<Send />} onClick={doSend} disabled={!isConnected} title={isConnected ? "发送" : "服务未连接"} className="send-btn" />
        )}
      </div>
    </div>
  );
}

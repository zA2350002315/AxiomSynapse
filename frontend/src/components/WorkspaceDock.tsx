import { useCallback, useEffect, useRef, useState } from "react";
import { useUi, toast, type DockTab, type DockTabKind } from "../store/ui";
import { useConsole } from "../store/console";
import {
  browseDirWithFiles,
  fetchPrograms,
  readWorkspaceFile,
  runTerminalCommand,
  type WorkspaceFileContent,
} from "../lib/api";
import type { ProgramSummary } from "../types";
import {
  Search, FileText, Terminal, Globe, MessageSquare, Plug, Zap,
  Plus, X, ChevronRight, Folder, ArrowLeft, Copy, RefreshCw, Play, Send, Loader2,
} from "../lib/icons";

function tabIcon(kind: DockTabKind) {
  switch (kind) {
    case "file": return <FileText size={13} />;
    case "terminal": return <Terminal size={13} />;
    case "browser": return <Globe size={13} />;
    case "side-qa": return <MessageSquare size={13} />;
    case "programs": return <Zap size={13} />;
    case "app-preview": return <Globe size={13} />;
    default: return <Search size={13} />;
  }
}

export default function WorkspaceDock() {
  const open = useUi((s) => s.dockOpen);
  const width = useUi((s) => s.dockWidth);
  const tabs = useUi((s) => s.dockTabs);
  const activeId = useUi((s) => s.activeDockTabId);
  const closeDock = useUi((s) => s.closeDock);
  const setDockWidth = useUi((s) => s.setDockWidth);
  const addDockTab = useUi((s) => s.addDockTab);
  const closeDockTab = useUi((s) => s.closeDockTab);
  const selectDockTab = useUi((s) => s.selectDockTab);
  const updateDockTab = useUi((s) => s.updateDockTab);

  const dragging = useRef(false);
  const startX = useRef(0);
  const startW = useRef(width);

  const onResizeDown = (e: React.PointerEvent) => {
    e.preventDefault();
    dragging.current = true;
    startX.current = e.clientX;
    startW.current = width;
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
  };
  const onResizeMove = (e: React.PointerEvent) => {
    if (!dragging.current) return;
    const delta = startX.current - e.clientX;
    setDockWidth(startW.current + delta);
  };
  const onResizeUp = () => { dragging.current = false; };

  if (!open) return null;

  const activeTab = tabs.find((t) => t.id === activeId) || tabs[0];

  return (
    <aside
      className="workspace-dock"
      style={{ width: `${width}px` }}
      aria-label="右侧工作台"
    >
      <div
        className="dock-resizer"
        onPointerDown={onResizeDown}
        onPointerMove={onResizeMove}
        onPointerUp={onResizeUp}
        onDoubleClick={() => setDockWidth(480)}
        title="拖拽调节宽度，双击重置"
      />
      <div className="dock-tabbar">
        <div className="dock-tabs" role="tablist">
          {tabs.map((t) => {
            const isActive = t.id === activeTab?.id;
            return (
              <div
                key={t.id}
                role="tab"
                aria-selected={isActive}
                className={"dock-tab" + (isActive ? " active" : "")}
                onClick={() => selectDockTab(t.id)}
              >
                <span className="dock-tab-ic">{tabIcon(t.kind)}</span>
                <span className="dock-tab-title">{t.title}</span>
                <button
                  type="button"
                  className="dock-tab-close"
                  onClick={(e) => { e.stopPropagation(); closeDockTab(t.id); }}
                  aria-label={`关闭 ${t.title}`}
                >
                  <X size={11} />
                </button>
              </div>
            );
          })}
          <button
            type="button"
            className="dock-add-btn"
            onClick={() => addDockTab("launcher")}
            title="新建工作台标签"
            aria-label="新建工作台标签"
          >
            <Plus size={14} />
          </button>
        </div>
        <button
          type="button"
          className="dock-close-btn"
          onClick={closeDock}
          title="收起右侧工作台 (Ctrl+\)"
          aria-label="收起右侧工作台"
        >
          <X size={15} />
        </button>
      </div>

      <div className="dock-body">
        {activeTab?.kind === "launcher" && (
          <DockLauncher
            tab={activeTab}
            onTransform={(kind, title, payload) => updateDockTab(activeTab.id, { kind, title, payload })}
          />
        )}
        {activeTab?.kind === "file" && (
          <DockFilePane
            tab={activeTab}
            onTitle={(title, payload) => updateDockTab(activeTab.id, { title, payload })}
          />
        )}
        {activeTab?.kind === "terminal" && <DockTerminalPane />}
        {activeTab?.kind === "browser" && (
          <DockBrowserPane
            initialUrl={activeTab.payload || ""}
            onUrlChange={(url) => updateDockTab(activeTab.id, { payload: url, title: url.replace(/^https?:\/\//, "").slice(0, 22) || "网页预览" })}
          />
        )}
        {activeTab?.kind === "side-qa" && <DockSideQaPane tabId={activeTab.id} />}
        {activeTab?.kind === "programs" && <DockProgramsPane reloadSeq={activeTab.reloadSeq} />}
        {activeTab?.kind === "app-preview" && <DockAppPreviewPane html={activeTab.payload || ""} />}
      </div>
    </aside>
  );
}

function DockLauncher({
  onTransform,
}: {
  tab: DockTab;
  onTransform: (kind: DockTabKind, title: string, payload?: string) => void;
}) {
  const [input, setInput] = useState("");
  const [selectedIdx, setSelectedIdx] = useState(0);
  const openSettings = useUi((s) => s.openSettings);
  const switchTab = useUi((s) => s.switchTab);

  const items: {
    id: string;
    label: string;
    sub?: string;
    icon: React.ReactNode;
    chevron?: boolean;
    keywords: string;
    action: () => void;
  }[] = [
    {
      id: "file", label: "Open File", sub: "浏览与预览工作区文件",
      icon: <FileText size={16} />, keywords: "open file 打开文件 源码 浏览",
      action: () => onTransform("file", "打开文件"),
    },
    {
      id: "terminal", label: "Terminal", sub: "工作区交互终端",
      icon: <Terminal size={16} />, keywords: "terminal 终端 shell 命令",
      action: () => onTransform("terminal", "终端"),
    },
    {
      id: "browser", label: "Browser", sub: "预览本地服务或网页",
      icon: <Globe size={16} />, keywords: "browser 浏览器 网页 预览 url",
      action: () => onTransform("browser", "网页预览"),
    },
    {
      id: "side-qa", label: "Side Question", sub: "独立侧边快问，不污染主会话",
      icon: <MessageSquare size={16} />, keywords: "side question 追问 问答 副窗",
      action: () => onTransform("side-qa", "侧边追问"),
    },
    {
      id: "programs", label: "Programs", sub: "并排查看与复用已沉淀程序",
      icon: <Zap size={16} />, keywords: "programs 程序库 复用 工作流",
      action: () => onTransform("programs", "程序库"),
    },
    {
      id: "plugins", label: "Plugins & MCP", sub: "管理 MCP 连接器与技能",
      icon: <Plug size={16} />, chevron: true, keywords: "plugins mcp 技能 插件",
      action: () => { openSettings(); switchTab("connectors"); },
    },
  ];

  const q = input.trim().toLowerCase();
  const visible = q ? items.filter((it) => `${it.label} ${it.sub || ""} ${it.keywords}`.toLowerCase().includes(q)) : items;
  const clampedIdx = visible.length > 0 ? Math.min(selectedIdx, visible.length - 1) : 0;

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const raw = input.trim();
    if (!raw) {
      if (visible[clampedIdx]) visible[clampedIdx].action();
      return;
    }
    if (/^https?:\/\//i.test(raw) || /^localhost:\d+/i.test(raw) || /^127\.0\.0\.1:\d+/i.test(raw)) {
      const url = /^https?:\/\//i.test(raw) ? raw : `http://${raw}`;
      onTransform("browser", url.replace(/^https?:\/\//, "").slice(0, 22), url);
      return;
    }
    if (visible.length > 0 && visible[clampedIdx]) {
      visible[clampedIdx].action();
      return;
    }
    // Treat as workspace file path
    onTransform("file", raw.split(/[\\/]/).pop() || raw, raw);
  };

  return (
    <div className="dock-launcher">
      <form className="dock-launcher-search" onSubmit={onSubmit}>
        <Search size={15} className="dock-launcher-search-ic" />
        <input
          type="text"
          value={input}
          onChange={(e) => { setInput(e.target.value); setSelectedIdx(0); }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown" && visible.length > 0) {
              e.preventDefault();
              setSelectedIdx((i) => (i + 1) % visible.length);
            } else if (e.key === "ArrowUp" && visible.length > 0) {
              e.preventDefault();
              setSelectedIdx((i) => (i - 1 + visible.length) % visible.length);
            } else if (e.key === "Escape" && input) {
              e.preventDefault();
              setInput("");
              setSelectedIdx(0);
            }
          }}
          placeholder="Search or enter a URL / 文件路径（↑↓ 选择，Enter 打开）"
        />
      </form>
      <div className="dock-launcher-menu">
        {visible.map((it, idx) => (
          <button
            key={it.id}
            type="button"
            className={"dock-launcher-item" + (idx === clampedIdx ? " selected" : "")}
            onMouseEnter={() => setSelectedIdx(idx)}
            onClick={it.action}
          >
            <span className="dock-launcher-item-ic">{it.icon}</span>
            <span className="dock-launcher-item-label">{it.label}</span>
            {it.sub && <span className="dock-launcher-item-sub">{it.sub}</span>}
            {it.chevron && <ChevronRight size={14} className="dock-launcher-item-chev" />}
          </button>
        ))}
        {visible.length === 0 && (
          <button
            type="button"
            className="dock-launcher-item"
            onClick={() => onTransform("file", input.trim().split(/[\\/]/).pop() || input.trim(), input.trim())}
          >
            <span className="dock-launcher-item-ic"><FileText size={16} /></span>
            <span className="dock-launcher-item-label">打开文件「{input.trim()}」</span>
          </button>
        )}
      </div>
    </div>
  );
}

function DockFilePane({
  tab,
  onTitle,
}: {
  tab: DockTab;
  onTitle: (title: string, payload?: string) => void;
}) {
  const workdir = useUi((s) => s.workdir);
  const [curDir, setCurDir] = useState(workdir || "");
  const [dirs, setDirs] = useState<string[]>([]);
  const [files, setFiles] = useState<{ name: string; path: string; size: number }[]>([]);
  const [parent, setParent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [fileData, setFileData] = useState<WorkspaceFileContent | null>(null);
  const [err, setErr] = useState("");

  const loadDir = useCallback(async (dirPath: string) => {
    setLoading(true);
    setErr("");
    try {
      const res = await browseDirWithFiles(dirPath);
      setCurDir(res.path || dirPath);
      setDirs(res.dirs || []);
      setFiles(res.files || []);
      setParent(res.parent || null);
    } catch (e) {
      setErr((e as Error)?.message || "目录读取失败");
    } finally {
      setLoading(false);
    }
  }, []);

  const openFile = useCallback(async (path: string) => {
    setLoading(true);
    setErr("");
    try {
      const data = await readWorkspaceFile(path);
      setFileData(data);
      onTitle(data.name, data.path);
    } catch (e) {
      setErr((e as Error)?.message || "文件读取失败");
    } finally {
      setLoading(false);
    }
  }, [onTitle]);

  useEffect(() => {
    if (tab.payload) {
      void openFile(tab.payload);
    } else {
      void loadDir(workdir || "");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab.payload, tab.reloadSeq]);

  if (fileData) {
    const lines = fileData.content ? fileData.content.split("\n").length : 0;
    return (
      <div className="dock-file-view">
        <div className="dock-subbar">
          <button type="button" className="mini-btn" onClick={() => { setFileData(null); void loadDir(curDir || workdir || ""); onTitle("打开文件", undefined); }}>
            <ArrowLeft size={12} /> 返回列表
          </button>
          <span className="dock-subbar-path" title={fileData.path}>{fileData.name}</span>
          <span className="dock-subbar-meta">{lines} 行</span>
          <button
            type="button"
            className="mini-btn"
            onClick={() => {
              void navigator.clipboard?.writeText(fileData.content).then(() => toast("已复制文件内容"));
            }}
            title="复制内容"
          >
            <Copy size={12} />
          </button>
          <button
            type="button"
            className="mini-btn"
            onClick={() => {
              useUi.getState().setPrefillText(`请帮我分析文件 ${fileData.path}：\n`);
              toast("已带入对话输入框");
            }}
          >
            问 AI
          </button>
        </div>
        {fileData.binary ? (
          <div className="dock-empty">二进制文件（{fileData.size} 字节），暂不支持文本预览</div>
        ) : (
          <pre className="dock-code-preview"><code>{fileData.content}</code></pre>
        )}
      </div>
    );
  }

  return (
    <div className="dock-file-browser">
      <div className="dock-subbar">
        {parent && (
          <button type="button" className="mini-btn" onClick={() => void loadDir(parent)} title="上级目录">
            <ArrowLeft size={12} />
          </button>
        )}
        <span className="dock-subbar-path" title={curDir}>{curDir || "工作目录"}</span>
        <button type="button" className="mini-btn" onClick={() => void loadDir(curDir)} disabled={loading}>
          <RefreshCw size={12} />
        </button>
      </div>
      {err && <div className="dock-err">{err}</div>}
      <div className="dock-file-list">
        {dirs.map((d) => {
          const name = d.split(/[\\/]/).filter(Boolean).pop() || d;
          return (
            <button key={d} type="button" className="dock-file-row" onClick={() => void loadDir(d)}>
              <Folder size={14} className="dock-file-ic dir" />
              <span className="dock-file-name">{name}</span>
              <ChevronRight size={13} className="dock-file-chev" />
            </button>
          );
        })}
        {files.map((f) => (
          <button key={f.path} type="button" className="dock-file-row" onClick={() => void openFile(f.path)}>
            <FileText size={14} className="dock-file-ic" />
            <span className="dock-file-name">{f.name}</span>
            <span className="dock-file-size">{f.size < 1024 ? `${f.size}B` : `${(f.size / 1024).toFixed(1)}KB`}</span>
          </button>
        ))}
        {!loading && dirs.length === 0 && files.length === 0 && (
          <div className="dock-empty">此目录为空</div>
        )}
      </div>
    </div>
  );
}

function DockTerminalPane() {
  const workdir = useUi((s) => s.workdir);
  const [cmd, setCmd] = useState("");
  const [running, setRunning] = useState(false);
  const [entries, setEntries] = useState<{
    id: number;
    cmd: string;
    stdout: string;
    stderr: string;
    exitCode: number;
    ms: number;
  }[]>([]);
  const histRef = useRef<string[]>([]);
  const histIdx = useRef(-1);
  const endRef = useRef<HTMLDivElement>(null);

  const exec = async (raw?: string) => {
    const command = (raw ?? cmd).trim();
    if (!command || running) return;
    setRunning(true);
    setCmd("");
    histRef.current = [...histRef.current.filter((x) => x !== command), command].slice(-30);
    histIdx.current = -1;
    try {
      const res = await runTerminalCommand(command, workdir || undefined);
      setEntries((prev) => [...prev, {
        id: Date.now(),
        cmd: command,
        stdout: res.stdout || "",
        stderr: res.stderr || "",
        exitCode: res.exit_code,
        ms: res.duration_ms,
      }]);
    } catch (e) {
      setEntries((prev) => [...prev, {
        id: Date.now(),
        cmd: command,
        stdout: "",
        stderr: (e as Error)?.message || "执行失败",
        exitCode: 1,
        ms: 0,
      }]);
    } finally {
      setRunning(false);
      setTimeout(() => endRef.current?.scrollIntoView({ behavior: "smooth" }), 30);
    }
  };

  return (
    <div className="dock-term">
      <div className="dock-subbar">
        <span className="dock-subbar-path" title={workdir}>{workdir || "当前工作目录"}</span>
        <button type="button" className="mini-btn" onClick={() => setEntries([])}>清空</button>
      </div>
      <div className="dock-term-out">
        {entries.length === 0 && (
          <div className="dock-term-welcome">
            在当前工作区直接运行命令（如 <code>git status</code>、<code>python --version</code>、<code>dir</code>）
          </div>
        )}
        {entries.map((en) => (
          <div key={en.id} className="dock-term-entry">
            <div className="dock-term-cmd">
              <span className="dock-term-prompt">$</span>
              <span>{en.cmd}</span>
              <span className={`dock-term-code ${en.exitCode === 0 ? "ok" : "err"}`}>
                exit {en.exitCode} · {en.ms}ms
              </span>
            </div>
            {en.stdout && <pre className="dock-term-stdout">{en.stdout}</pre>}
            {en.stderr && <pre className="dock-term-stderr">{en.stderr}</pre>}
          </div>
        ))}
        <div ref={endRef} />
      </div>
      <form className="dock-term-form" onSubmit={(e) => { e.preventDefault(); void exec(); }}>
        <span className="dock-term-prompt">$</span>
        <input
          type="text"
          value={cmd}
          onChange={(e) => setCmd(e.target.value)}
          onKeyDown={(e) => {
            const h = histRef.current;
            if (e.key === "ArrowUp" && h.length) {
              e.preventDefault();
              histIdx.current = histIdx.current === -1 ? h.length - 1 : Math.max(0, histIdx.current - 1);
              setCmd(h[histIdx.current]);
            } else if (e.key === "ArrowDown" && histIdx.current !== -1) {
              e.preventDefault();
              histIdx.current = histIdx.current + 1 >= h.length ? -1 : histIdx.current + 1;
              setCmd(histIdx.current === -1 ? "" : h[histIdx.current]);
            }
          }}
          placeholder="输入命令后按 Enter 执行…"
          disabled={running}
        />
        <button type="submit" className="mini-btn primary" disabled={running || !cmd.trim()}>
          {running ? <Loader2 size={12} className="spin" /> : <Play size={12} />}
        </button>
      </form>
    </div>
  );
}

function DockBrowserPane({
  initialUrl,
  onUrlChange,
}: {
  initialUrl: string;
  onUrlChange: (url: string) => void;
}) {
  const [urlInput, setUrlInput] = useState(initialUrl || "http://127.0.0.1:8765/api/docs");
  const [activeUrl, setActiveUrl] = useState(initialUrl || "http://127.0.0.1:8765/api/docs");
  const [key, setKey] = useState(0);

  const navigate = (e: React.FormEvent) => {
    e.preventDefault();
    const raw = urlInput.trim();
    if (!raw) return;
    const normalized = /^https?:\/\//i.test(raw) ? raw : `http://${raw}`;
    setUrlInput(normalized);
    setActiveUrl(normalized);
    onUrlChange(normalized);
    setKey((k) => k + 1);
  };

  return (
    <div className="dock-browser">
      <form className="dock-subbar" onSubmit={navigate}>
        <input
          type="text"
          className="dock-url-input"
          value={urlInput}
          onChange={(e) => setUrlInput(e.target.value)}
          placeholder="输入 http://localhost:... 或网页地址"
        />
        <button type="button" className="mini-btn" onClick={() => setKey((k) => k + 1)} title="刷新">
          <RefreshCw size={12} />
        </button>
      </form>
      <iframe
        key={key}
        src={activeUrl}
        title="工作台网页预览"
        className="dock-browser-frame"
        sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
      />
    </div>
  );
}

function DockSideQaPane({ tabId }: { tabId: string }) {
  const model = useConsole((s) => s.settings.model);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [msgs, setMsgs] = useState<{ role: "user" | "assistant"; content: string }[]>([]);
  const endRef = useRef<HTMLDivElement>(null);

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = input.trim();
    if (!text || busy) return;
    const next = [...msgs, { role: "user" as const, content: text }];
    setMsgs(next);
    setInput("");
    setBusy(true);
    try {
      const r = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          thread_id: tabId,
          messages: next,
          model: model || undefined,
          mode: "ask",
        }),
      });
      const raw = await r.json();
      const data = raw?.data || raw;
      const reply = data?.reply || data?.error || "（无回复）";
      setMsgs((prev) => [...prev, { role: "assistant", content: String(reply) }]);
    } catch (err) {
      setMsgs((prev) => [...prev, { role: "assistant", content: `⚠️ ${(err as Error)?.message || "请求失败"}` }]);
    } finally {
      setBusy(false);
      setTimeout(() => endRef.current?.scrollIntoView({ behavior: "smooth" }), 30);
    }
  };

  return (
    <div className="dock-qa">
      <div className="dock-subbar">
        <span className="dock-subbar-path">独立侧边快问（不进入主对话上下文）</span>
        <button type="button" className="mini-btn" onClick={() => setMsgs([])}>清空</button>
      </div>
      <div className="dock-qa-list">
        {msgs.length === 0 && (
          <div className="dock-empty">随时在这里查概念、问语法或做临时草稿，不影响左侧主任务上下文。</div>
        )}
        {msgs.map((m, i) => (
          <div key={i} className={`dock-qa-msg ${m.role}`}>
            <div className="dock-qa-role">{m.role === "user" ? "我" : "小E"}</div>
            <div className="dock-qa-text">{m.content}</div>
          </div>
        ))}
        {busy && <div className="dock-qa-thinking"><Loader2 size={13} className="spin" /> 思考中…</div>}
        <div ref={endRef} />
      </div>
      <form className="dock-qa-form" onSubmit={send}>
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="输入侧边问题，Enter 发送…"
          disabled={busy}
        />
        <button type="submit" className="mini-btn primary" disabled={busy || !input.trim()}>
          <Send size={12} />
        </button>
      </form>
    </div>
  );
}

function DockProgramsPane({ reloadSeq }: { reloadSeq?: number }) {
  const [programs, setPrograms] = useState<ProgramSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const openPrograms = useUi((s) => s.openPrograms);
  const setPrefillText = useUi((s) => s.setPrefillText);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchPrograms();
      setPrograms(res.programs || []);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load, reloadSeq]);

  return (
    <div className="dock-file-browser">
      <div className="dock-subbar">
        <span className="dock-subbar-path">已沉淀程序（{programs.length}）</span>
        <button type="button" className="mini-btn" onClick={openPrograms}>完整视图</button>
        <button type="button" className="mini-btn" onClick={() => void load()} disabled={loading}>
          <RefreshCw size={12} />
        </button>
      </div>
      <div className="dock-file-list">
        {programs.map((p) => (
          <div key={p.id} className="dock-prog-row">
            <div className="dock-prog-info">
              <div className="dock-prog-title">{p.capability || p.id}</div>
              <div className="dock-prog-meta">
                <code>{p.id}</code> · {p.nodes} 节点 · {p.routed ? "已毕业" : p.automatic_candidate ? "自动候选" : "已停用"}
              </div>
            </div>
            <button
              type="button"
              className="mini-btn"
              onClick={() => {
                setPrefillText(`@program ${p.id} `);
                toast(`已将 ${p.id} 带入左侧输入框`);
              }}
            >
              <Play size={11} /> 复用
            </button>
          </div>
        ))}
        {!loading && programs.length === 0 && (
          <div className="dock-empty">暂无已沉淀程序</div>
        )}
      </div>
    </div>
  );
}

function DockAppPreviewPane({ html }: { html: string }) {
  const [showCode, setShowCode] = useState(false);
  return (
    <div className="dock-browser">
      <div className="dock-subbar">
        <span className="dock-subbar-path">实时应用预览（自动同步自对话）</span>
        <button type="button" className="mini-btn" onClick={() => setShowCode((v) => !v)}>
          {showCode ? "查看预览" : "查看源码"}
        </button>
      </div>
      {showCode ? (
        <pre className="dock-code-preview"><code>{html}</code></pre>
      ) : (
        <iframe
          srcDoc={html}
          title="实时应用预览"
          className="dock-browser-frame"
          sandbox="allow-scripts allow-forms allow-modals"
        />
      )}
    </div>
  );
}

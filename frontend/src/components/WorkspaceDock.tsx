import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronRight,
  Columns2,
  ExternalLink,
  FileCode2,
  FileDiff,
  Folder,
  FolderOpen,
  GitBranch,
  Globe,
  Loader2,
  MessageSquarePlus,
  Play,
  Plug,
  RefreshCw,
  Search,
  Sparkles,
  Terminal as TerminalIcon,
  X,
} from "lucide-react";
import { getJson, postJson } from "../lib/api";
import { useConsole } from "../store/console";
import { useUi, type DockTab, type DockTabKind } from "../store/ui";

interface BrowseItem {
  name: string;
  path: string;
  size?: number;
}

interface BrowsePayload {
  current?: string;
  parent?: string;
  dirs?: BrowseItem[];
  files?: BrowseItem[];
}

interface FileReadPayload {
  path: string;
  name: string;
  size: number;
  ext: string;
  binary: boolean;
  truncated: boolean;
  content: string;
}

interface GitDiffFile {
  status: string;
  path: string;
  additions: number;
  deletions: number;
  diff: string;
}

interface GitDiffPayload {
  is_git: boolean;
  branch: string;
  cwd: string;
  files: GitDiffFile[];
  total_additions: number;
  total_deletions: number;
}

interface TermEntry {
  id: string;
  cmd: string;
  stdout: string;
  stderr: string;
  exit_code: number;
  duration_ms: number;
}

interface SideQaMsg {
  role: "user" | "assistant";
  content: string;
}

const LAUNCHER_ITEMS: Array<{
  kind: DockTabKind | "plugins";
  label: string;
  sub: string;
  icon: typeof FileCode2;
  hasChevron?: boolean;
}> = [
  { kind: "review", label: "Review", sub: "Git Diff 变更审阅", icon: FileDiff },
  { kind: "file", label: "Open File", sub: "查看工作区源码", icon: FileCode2 },
  { kind: "terminal", label: "Terminal", sub: "工作区交互终端", icon: TerminalIcon },
  { kind: "browser", label: "Browser", sub: "内置网页预览", icon: Globe },
  { kind: "side-qa", label: "Side Question", sub: "不打断主线的并行追问", icon: MessageSquarePlus },
  { kind: "programs", label: "Programs", sub: "复用程序库", icon: Sparkles },
  { kind: "plugins", label: "Plugins", sub: "MCP 与技能", icon: Plug, hasChevron: true },
];

function kindIcon(kind: DockTabKind) {
  switch (kind) {
    case "review": return <FileDiff size={13} />;
    case "file": return <FileCode2 size={13} />;
    case "terminal": return <TerminalIcon size={13} />;
    case "browser": return <Globe size={13} />;
    case "side-qa": return <MessageSquarePlus size={13} />;
    case "programs": return <Sparkles size={13} />;
    case "app-preview": return <Globe size={13} />;
    default: return <Search size={13} />;
  }
}

function DockLauncher({ tab, isFocused }: { tab: DockTab; isFocused: boolean }) {
  const [query, setQuery] = useState("");
  const [selectedIdx, setSelectedIdx] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const updateDockTab = useUi((s) => s.updateDockTab);
  const openSettings = useUi((s) => s.openSettings);
  const switchTab = useUi((s) => s.switchTab);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return LAUNCHER_ITEMS;
    return LAUNCHER_ITEMS.filter(
      (item) => item.label.toLowerCase().includes(q) || item.sub.toLowerCase().includes(q),
    );
  }, [query]);

  useEffect(() => { setSelectedIdx(0); }, [query]);
  useEffect(() => {
    if (isFocused) inputRef.current?.focus();
  }, [isFocused]);

  const openItem = (kind: DockTabKind | "plugins") => {
    if (kind === "plugins") {
      openSettings();
      switchTab("connectors");
      return;
    }
    const labels: Record<DockTabKind, string> = {
      launcher: "New Pane",
      review: "Review",
      file: "Open File",
      terminal: "Terminal",
      browser: "Browser",
      "side-qa": "Side Question",
      programs: "Programs",
      "app-preview": "Preview",
    };
    updateDockTab(tab.id, { kind, title: labels[kind] });
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (filtered.length > 0) setSelectedIdx((i) => (i + 1) % filtered.length);
      return;
    }
    if (e.key === "ArrowUp") {
      e.preventDefault();
      if (filtered.length > 0) setSelectedIdx((i) => (i - 1 + filtered.length) % filtered.length);
      return;
    }
    if (e.key === "Escape") {
      if (query) { e.preventDefault(); setQuery(""); }
      return;
    }
    if (e.key !== "Enter") return;
    const raw = query.trim();
    if (/^(https?:\/\/|localhost[:/]|127\.0\.0\.1[:/])/i.test(raw)) {
      const url = /^https?:\/\//i.test(raw) ? raw : `http://${raw}`;
      updateDockTab(tab.id, { kind: "browser", title: raw.replace(/^https?:\/\//i, "").slice(0, 22), payload: url });
      return;
    }
    if (raw.includes("/") || raw.includes("\\") || /\.[a-z0-9]{1,6}$/i.test(raw)) {
      updateDockTab(tab.id, { kind: "file", title: raw.split(/[\\/]/).pop() || "File", payload: raw });
      return;
    }
    if (filtered.length > 0) {
      openItem(filtered[Math.min(selectedIdx, filtered.length - 1)].kind);
    }
  };

  return (
    <div className="codex-launcher">
      <div className="codex-launcher-search">
        <Search size={15} className="codex-launcher-search-ic" />
        <input
          ref={inputRef}
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Search or enter a URL"
          aria-label="Search or enter a URL"
        />
      </div>
      <div className="codex-launcher-menu" role="menu">
        {filtered.map((item, idx) => {
          const Icon = item.icon;
          const active = idx === selectedIdx;
          return (
            <button
              key={item.kind}
              type="button"
              role="menuitem"
              className={`codex-launcher-item${active ? " selected" : ""}`}
              onMouseEnter={() => setSelectedIdx(idx)}
              onClick={() => openItem(item.kind)}
            >
              <span className="codex-launcher-item-ic"><Icon size={16} strokeWidth={1.7} /></span>
              <span className="codex-launcher-item-label">{item.label}</span>
              <span className="codex-launcher-item-sub">{item.sub}</span>
              {item.hasChevron && <ChevronRight size={14} className="codex-launcher-item-chev" />}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function DockReviewPane({ tab }: { tab: DockTab }) {
  const [data, setData] = useState<GitDiffPayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const splitDockPane = useUi((s) => s.splitDockPane);

  const load = async () => {
    setLoading(true);
    setErr("");
    try {
      const res = await getJson<GitDiffPayload>("/api/git/diff");
      setData(res);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "加载 Git Diff 失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(); }, [tab.reloadSeq]);

  return (
    <div className="codex-review">
      <div className="codex-subbar">
        <span className="codex-branch-pill">
          <GitBranch size={12} />
          <span>{data?.branch || "workspace"}</span>
        </span>
        {data && (
          <span className="codex-diff-stats">
            <span className="diff-add">+{data.total_additions}</span>
            <span className="diff-del">-{data.total_deletions}</span>
            <span className="diff-cnt">{data.files.length} files</span>
          </span>
        )}
        <button type="button" className="codex-mini-btn" onClick={() => void load()} title="刷新变更">
          <RefreshCw size={12} className={loading ? "spin" : ""} />
        </button>
      </div>
      {err && <div className="dock-err">{err}</div>}
      <div className="codex-review-body">
        {loading && !data ? (
          <div className="dock-empty">正在读取工作区变更…</div>
        ) : !data?.is_git ? (
          <div className="dock-empty">当前工作目录不是 Git 仓库。<br />按 <code>Ctrl+\</code> 可拆出文件或终端分屏。</div>
        ) : data.files.length === 0 ? (
          <div className="dock-empty">
            工作区干净，暂无未提交改动。<br />
            <span>AI 修改文件后会自动同步显示在这里 · <code>Ctrl+J</code> 开关终端</span>
          </div>
        ) : (
          data.files.map((f) => {
            const isCol = !!collapsed[f.path];
            const lines = (f.diff || "").split("\n");
            return (
              <div key={f.path} className="codex-diff-card">
                <div className="codex-diff-file-head" onClick={() => setCollapsed((m) => ({ ...m, [f.path]: !m[f.path] }))}>
                  <span className={`codex-diff-badge st-${f.status === "??" ? "new" : f.status.toLowerCase().slice(0, 1)}`}>
                    {f.status === "??" ? "U" : f.status}
                  </span>
                  <span className="codex-diff-path" title={f.path}>{f.path}</span>
                  <span className="codex-diff-file-nums">
                    {f.additions > 0 && <span className="diff-add">+{f.additions}</span>}
                    {f.deletions > 0 && <span className="diff-del">-{f.deletions}</span>}
                  </span>
                  <button
                    type="button"
                    className="codex-mini-btn"
                    title="在相邻分屏打开完整文件"
                    onClick={(e) => {
                      e.stopPropagation();
                      splitDockPane(tab.id, "file", f.path);
                    }}
                  >
                    <ExternalLink size={11} />
                  </button>
                </div>
                {!isCol && (
                  <pre className="codex-diff-code">
                    {lines.map((ln, idx) => {
                      let cls = "diff-ln";
                      if (ln.startsWith("@@")) cls += " hunk";
                      else if (ln.startsWith("+") && !ln.startsWith("+++")) cls += " add";
                      else if (ln.startsWith("-") && !ln.startsWith("---")) cls += " del";
                      else if (ln.startsWith("diff ") || ln.startsWith("index ") || ln.startsWith("---") || ln.startsWith("+++")) cls += " meta";
                      return <div key={idx} className={cls}>{ln || " "}</div>;
                    })}
                  </pre>
                )}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}

function DockFilePane({ tab }: { tab: DockTab }) {
  const updateDockTab = useUi((s) => s.updateDockTab);
  const [dir, setDir] = useState("");
  const [listing, setListing] = useState<BrowsePayload | null>(null);
  const [file, setFile] = useState<FileReadPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");

  const loadDir = async (target = "") => {
    setLoading(true);
    setErr("");
    setFile(null);
    try {
      const q = target ? `?path=${encodeURIComponent(target)}&files=1` : "?files=1";
      const data = await getJson<BrowsePayload>(`/api/browse${q}`);
      setListing(data);
      setDir(data.current || target);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "读取目录失败");
    } finally {
      setLoading(false);
    }
  };

  const openFile = async (path: string) => {
    setLoading(true);
    setErr("");
    try {
      const data = await getJson<FileReadPayload>(`/api/file/read?path=${encodeURIComponent(path)}`);
      setFile(data);
      updateDockTab(tab.id, { title: data.name || "File", payload: data.path });
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "读取文件失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (tab.payload) void openFile(tab.payload);
    else void loadDir("");
  }, [tab.payload, tab.reloadSeq]);

  if (file) {
    return (
      <div className="dock-file-view">
        <div className="codex-subbar">
          <button type="button" className="codex-mini-btn" onClick={() => void loadDir("")}>← 目录</button>
          <span className="dock-subbar-path" title={file.path}>{file.path}</span>
          <span className="dock-subbar-meta">{(file.size / 1024).toFixed(1)} KB</span>
        </div>
        {file.binary ? (
          <div className="dock-empty">二进制文件，暂不支持文本预览</div>
        ) : (
          <pre className="dock-code-preview"><code>{file.content}</code></pre>
        )}
      </div>
    );
  }

  return (
    <div className="dock-file-browser">
      <div className="codex-subbar">
        <FolderOpen size={13} />
        <span className="dock-subbar-path" title={dir}>{dir || "工作区"}</span>
        {listing?.parent && listing.parent !== dir && (
          <button type="button" className="codex-mini-btn" onClick={() => void loadDir(listing.parent)}>上级</button>
        )}
      </div>
      {err && <div className="dock-err">{err}</div>}
      <div className="dock-file-list">
        {loading && <div className="dock-empty">加载中…</div>}
        {!loading && (listing?.dirs || []).map((d) => (
          <button key={d.path} type="button" className="dock-file-row" onClick={() => void loadDir(d.path)}>
            <Folder size={14} className="dock-file-ic dir" />
            <span className="dock-file-name">{d.name}</span>
            <ChevronRight size={13} className="dock-file-chev" />
          </button>
        ))}
        {!loading && (listing?.files || []).map((f) => (
          <button key={f.path} type="button" className="dock-file-row" onClick={() => void openFile(f.path)}>
            <FileCode2 size={14} className="dock-file-ic" />
            <span className="dock-file-name">{f.name}</span>
            {typeof f.size === "number" && (
              <span className="dock-file-size">{f.size < 1024 ? `${f.size}B` : `${(f.size / 1024).toFixed(1)}K`}</span>
            )}
          </button>
        ))}
        {!loading && !(listing?.dirs?.length || listing?.files?.length) && (
          <div className="dock-empty">当前目录为空</div>
        )}
      </div>
    </div>
  );
}

function DockTerminalPane() {
  const [cmd, setCmd] = useState("");
  const [running, setRunning] = useState(false);
  const [entries, setEntries] = useState<TermEntry[]>([]);
  const [cwd, setCwd] = useState("");
  const outRef = useRef<HTMLDivElement>(null);

  const runCmd = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const trimmed = cmd.trim();
    if (!trimmed || running) return;
    setRunning(true);
    setCmd("");
    try {
      const res = await postJson<{ stdout: string; stderr: string; exit_code: number; cwd: string; duration_ms: number }>(
        "/api/terminal/run",
        { command: trimmed, cwd: cwd || undefined },
      );
      if (res.cwd) setCwd(res.cwd);
      setEntries((prev) => [
        ...prev,
        {
          id: `${Date.now()}`,
          cmd: trimmed,
          stdout: res.stdout || "",
          stderr: res.stderr || "",
          exit_code: res.exit_code ?? 0,
          duration_ms: res.duration_ms ?? 0,
        },
      ]);
    } catch (err: unknown) {
      setEntries((prev) => [
        ...prev,
        {
          id: `${Date.now()}`,
          cmd: trimmed,
          stdout: "",
          stderr: err instanceof Error ? err.message : "执行失败",
          exit_code: 1,
          duration_ms: 0,
        },
      ]);
    } finally {
      setRunning(false);
      requestAnimationFrame(() => {
        if (outRef.current) outRef.current.scrollTop = outRef.current.scrollHeight;
      });
    }
  };

  return (
    <div className="dock-term">
      <div className="codex-subbar">
        <TerminalIcon size={13} />
        <span className="dock-subbar-path">{cwd || "当前工作区终端"}</span>
        {entries.length > 0 && (
          <button type="button" className="codex-mini-btn" onClick={() => setEntries([])}>清空</button>
        )}
      </div>
      <div className="dock-term-out" ref={outRef}>
        {entries.length === 0 && (
          <div className="dock-term-welcome">
            在当前工作区直接执行命令（例如 <code>git status</code>、<code>pytest</code>、<code>dir</code>）。
          </div>
        )}
        {entries.map((it) => (
          <div key={it.id} className="dock-term-entry">
            <div className="dock-term-cmd">
              <span className="dock-term-prompt">$</span>
              <span>{it.cmd}</span>
              <span className={`dock-term-code ${it.exit_code === 0 ? "ok" : "err"}`}>
                {it.exit_code === 0 ? `${it.duration_ms}ms` : `exit ${it.exit_code}`}
              </span>
            </div>
            {it.stdout && <pre className="dock-term-stdout">{it.stdout}</pre>}
            {it.stderr && <pre className="dock-term-stderr">{it.stderr}</pre>}
          </div>
        ))}
      </div>
      <form className="dock-term-form" onSubmit={runCmd}>
        <span className="dock-term-prompt">$</span>
        <input
          type="text"
          value={cmd}
          onChange={(e) => setCmd(e.target.value)}
          placeholder="输入命令后回车执行…"
          disabled={running}
        />
        <button type="submit" className="codex-mini-btn" disabled={running || !cmd.trim()}>
          {running ? <Loader2 size={12} className="spin" /> : <Play size={12} />}
        </button>
      </form>
    </div>
  );
}

function DockBrowserPane({ tab }: { tab: DockTab }) {
  const updateDockTab = useUi((s) => s.updateDockTab);
  const [input, setInput] = useState(tab.payload || "http://127.0.0.1:8765/");
  const [url, setUrl] = useState(tab.payload || "http://127.0.0.1:8765/");
  const [frameKey, setFrameKey] = useState(0);

  const navigate = (e?: React.FormEvent) => {
    e?.preventDefault();
    const raw = input.trim();
    if (!raw) return;
    const normalized = /^https?:\/\//i.test(raw) ? raw : `http://${raw}`;
    setUrl(normalized);
    setInput(normalized);
    setFrameKey((k) => k + 1);
    updateDockTab(tab.id, { payload: normalized, title: normalized.replace(/^https?:\/\//i, "").slice(0, 22) });
  };

  return (
    <div className="dock-browser">
      <form className="codex-subbar" onSubmit={navigate}>
        <Globe size={13} />
        <input
          className="dock-url-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="输入 URL（如 http://127.0.0.1:3000）"
        />
        <button type="button" className="codex-mini-btn" onClick={() => setFrameKey((k) => k + 1)} title="刷新">
          <RefreshCw size={12} />
        </button>
        <a className="codex-mini-btn" href={url} target="_blank" rel="noreferrer" title="新窗口打开">
          <ExternalLink size={12} />
        </a>
      </form>
      <iframe
        key={frameKey}
        className="dock-browser-frame"
        src={url}
        title="Browser Preview"
        sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
      />
    </div>
  );
}

function DockSideQaPane() {
  const model = useConsole((s) => s.settings.model);
  const [msgs, setMsgs] = useState<SideQaMsg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [sessionId] = useState(() => `side-${Date.now().toString(36)}`);
  const listRef = useRef<HTMLDivElement>(null);

  const send = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const text = input.trim();
    if (!text || busy) return;
    setInput("");
    setMsgs((prev) => [...prev, { role: "user", content: text }]);
    setBusy(true);
    try {
      const data = await postJson<{ reply?: string; data?: { reply?: string }; error?: string }>("/api/chat", {
        message: text,
        session: sessionId,
        model: model || undefined,
        mode: "chat",
        stream: false,
      });
      const reply = data?.reply || data?.data?.reply || data?.error || "（无回复）";
      setMsgs((prev) => [...prev, { role: "assistant", content: String(reply) }]);
    } catch (err: unknown) {
      setMsgs((prev) => [
        ...prev,
        { role: "assistant", content: `请求失败：${err instanceof Error ? err.message : String(err)}` },
      ]);
    } finally {
      setBusy(false);
      requestAnimationFrame(() => {
        if (listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight;
      });
    }
  };

  return (
    <div className="dock-qa">
      <div className="codex-subbar">
        <MessageSquarePlus size={13} />
        <span className="dock-subbar-path">并行侧边追问（独立上下文）</span>
      </div>
      <div className="dock-qa-list" ref={listRef}>
        {msgs.length === 0 && (
          <div className="dock-empty">随时在这里快速查概念或追问细节，完全不影响左侧主对话。</div>
        )}
        {msgs.map((m, idx) => (
          <div key={idx} className={`dock-qa-msg ${m.role}`}>
            <div className="dock-qa-role">{m.role === "user" ? "你" : "小E"}</div>
            <div className="dock-qa-text">{m.content}</div>
          </div>
        ))}
        {busy && <div className="dock-qa-thinking"><Loader2 size={13} className="spin" /> 思考中…</div>}
      </div>
      <form className="dock-qa-form" onSubmit={send}>
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="输入侧边追问…"
          disabled={busy}
        />
        <button type="submit" className="codex-mini-btn" disabled={busy || !input.trim()}>发送</button>
      </form>
    </div>
  );
}

function DockProgramsPane({ tab }: { tab: DockTab }) {
  const openPrograms = useUi((s) => s.openPrograms);
  const setPrefillText = useUi((s) => s.setPrefillText);
  const [items, setItems] = useState<Array<{ id: string; title: string; run_count: number }>>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setLoading(true);
    getJson<{ programs?: Array<{ id: string; title: string; run_count: number }> }>("/api/program?mode=list")
      .then((d) => setItems(Array.isArray(d?.programs) ? d.programs : []))
      .catch(() => setItems([]))
      .finally(() => setLoading(false));
  }, [tab.reloadSeq]);

  return (
    <div className="dock-file-browser">
      <div className="codex-subbar">
        <Sparkles size={13} />
        <span className="dock-subbar-path">可复用程序库（{items.length}）</span>
        <button type="button" className="codex-mini-btn" onClick={openPrograms}>完整视图</button>
      </div>
      <div className="dock-file-list">
        {loading && <div className="dock-empty">加载中…</div>}
        {!loading && items.length === 0 && <div className="dock-empty">暂无已沉淀程序</div>}
        {!loading && items.map((p) => (
          <div key={p.id} className="dock-prog-row">
            <div className="dock-prog-info">
              <div className="dock-prog-title">{p.title || p.id}</div>
              <div className="dock-prog-meta"><code>{p.id}</code> · 复用 {p.run_count || 0} 次</div>
            </div>
            <button
              type="button"
              className="codex-mini-btn"
              onClick={() => setPrefillText(`@${p.id} `)}
            >
              引用
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}

function DockAppPreviewPane({ tab }: { tab: DockTab }) {
  const [showCode, setShowCode] = useState(false);
  const html = tab.payload || "";
  return (
    <div className="dock-browser">
      <div className="codex-subbar">
        <Globe size={13} />
        <span className="dock-subbar-path">{tab.title || "应用实时预览"}</span>
        <button type="button" className="codex-mini-btn" onClick={() => setShowCode((v) => !v)}>
          {showCode ? "预览" : "源码"}
        </button>
      </div>
      {showCode ? (
        <pre className="dock-code-preview"><code>{html}</code></pre>
      ) : (
        <iframe
          key={tab.reloadSeq || 1}
          className="dock-browser-frame"
          srcDoc={html}
          title={tab.title || "App Preview"}
          sandbox="allow-scripts allow-forms allow-modals"
        />
      )}
    </div>
  );
}

function CodexPane({ pane, isFocused, canSplit }: { pane: DockTab; isFocused: boolean; canSplit: boolean }) {
  const selectDockTab = useUi((s) => s.selectDockTab);
  const closeDockTab = useUi((s) => s.closeDockTab);
  const splitDockPane = useUi((s) => s.splitDockPane);
  const updateDockTab = useUi((s) => s.updateDockTab);
  const setDockTabWidth = useUi((s) => s.setDockTabWidth);

  const onResizeDown = (e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = pane.width || 420;
    const onMove = (ev: MouseEvent) => {
      setDockTabWidth(pane.id, startW + (startX - ev.clientX));
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  return (
    <section
      className={`codex-pane${isFocused ? " focused" : ""}`}
      style={{ width: `${pane.width || 420}px` }}
      aria-label={pane.title}
      onMouseDown={() => { if (!isFocused) selectDockTab(pane.id); }}
    >
      <div className="codex-divider" onMouseDown={onResizeDown} title="拖拽调整该分屏宽度" />
      <header className="codex-pane-head">
        <button
          type="button"
          className="codex-pane-title-btn"
          title={pane.kind === "launcher" ? "选择或搜索面板" : "点击切换此分屏内容"}
          onClick={() => {
            if (pane.kind !== "launcher") {
              updateDockTab(pane.id, { kind: "launcher", title: "New Pane" });
            }
          }}
        >
          <span className="codex-pane-ic">{kindIcon(pane.kind)}</span>
          <span className="codex-pane-title">{pane.title}</span>
        </button>
        <div className="codex-pane-actions">
          {canSplit && (
            <button
              type="button"
              className="codex-icon-btn"
              title="右侧拆出新同级分屏 (Ctrl+\)"
              onClick={() => splitDockPane(pane.id, "launcher")}
            >
              <Columns2 size={13} />
            </button>
          )}
          <button
            type="button"
            className="codex-icon-btn"
            title="关闭此分屏 (Alt+W)"
            onClick={() => closeDockTab(pane.id)}
          >
            <X size={13} />
          </button>
        </div>
      </header>
      <div className="dock-body">
        {pane.kind === "launcher" && <DockLauncher tab={pane} isFocused={isFocused} />}
        {pane.kind === "review" && <DockReviewPane tab={pane} />}
        {pane.kind === "file" && <DockFilePane tab={pane} />}
        {pane.kind === "terminal" && <DockTerminalPane />}
        {pane.kind === "browser" && <DockBrowserPane tab={pane} />}
        {pane.kind === "side-qa" && <DockSideQaPane />}
        {pane.kind === "programs" && <DockProgramsPane tab={pane} />}
        {pane.kind === "app-preview" && <DockAppPreviewPane tab={pane} />}
      </div>
    </section>
  );
}

export function WorkspaceDock() {
  const dockOpen = useUi((s) => s.dockOpen);
  const dockTabs = useUi((s) => s.dockTabs);
  const activeDockTabId = useUi((s) => s.activeDockTabId);
  const splitDockPane = useUi((s) => s.splitDockPane);
  const setDockTabWidth = useUi((s) => s.setDockTabWidth);
  const [draggingEdge, setDraggingEdge] = useState(false);

  const visiblePanes = dockOpen ? dockTabs : [];
  const canSplitMore = visiblePanes.length < 3;

  // 非点击式交互：从窗口最右边缘直接向左拖拽，无缝拉出一个新的同级分屏并实时调宽
  const onEdgePullDown = (e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    let spawnedId: string | null = null;
    setDraggingEdge(true);

    const onMove = (ev: MouseEvent) => {
      const delta = startX - ev.clientX;
      if (!spawnedId && delta >= 24) {
        const beforeIds = new Set(useUi.getState().dockTabs.map((t) => t.id));
        splitDockPane(undefined, "launcher", undefined, Math.max(300, Math.min(640, delta + 260)));
        const created = useUi.getState().dockTabs.find((t) => !beforeIds.has(t.id));
        spawnedId = created?.id || null;
      } else if (spawnedId) {
        setDockTabWidth(spawnedId, Math.max(260, Math.min(760, delta + 240)));
      }
    };
    const onUp = () => {
      setDraggingEdge(false);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  return (
    <>
      {visiblePanes.map((pane) => (
        <CodexPane
          key={pane.id}
          pane={pane}
          isFocused={pane.id === activeDockTabId}
          canSplit={canSplitMore}
        />
      ))}
      {canSplitMore && (
        <div
          className={`codex-edge-pull${draggingEdge ? " dragging" : ""}`}
          onMouseDown={onEdgePullDown}
          title="向左拖拽拉出新同级分屏 (Ctrl+\)"
          aria-label="向左拖拽拉出新同级分屏"
        >
          <span className="codex-edge-pill" />
        </div>
      )}
    </>
  );
}

export default WorkspaceDock;

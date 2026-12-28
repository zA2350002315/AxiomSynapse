import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  ChevronRight,
  Columns2,
  Copy,
  Edit3,
  ExternalLink,
  Eye,
  FileCode2,
  FileDiff,
  FilePlus2,
  Folder,
  FolderOpen,
  GitBranch,
  GitFork,
  Globe,
  Laptop,
  Loader2,
  MessageSquarePlus,
  Play,
  Plug,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Smartphone,
  Tablet,
  Terminal as TerminalIcon,
  Trash2,
  X,
} from "lucide-react";
import { getJson, postJson } from "../lib/api";
import { useConsole } from "../store/console";
import { askConfirm, toast, useUi, type DockTab, type DockTabKind } from "../store/ui";
import Markdown from "./Markdown";
import { DockPluginsPane } from "./dock/DockPluginsPane";
import { DockForkLabPane } from "./dock/DockForkLabPane";

interface BrowseItem {
  name: string;
  path: string;
  size?: number;
}

interface BrowsePayload {
  path?: string;
  current?: string;
  parent?: string | null;
  dirs?: Array<string | BrowseItem>;
  files?: BrowseItem[];
}

interface FileReadPayload {
  path: string;
  name: string;
  size: number;
  ext: string;
  is_dir?: boolean;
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
  kind: DockTabKind;
  label: string;
  sub: string;
  icon: typeof FileCode2;
  hasChevron?: boolean;
}> = [
  { kind: "review", label: "Review", sub: "Git Diff 变更审阅", icon: FileDiff },
  { kind: "file", label: "Open File", sub: "查看与编辑工作区源码", icon: FileCode2 },
  { kind: "terminal", label: "Terminal", sub: "工作区交互终端", icon: TerminalIcon },
  { kind: "browser", label: "Browser", sub: "内置网页与多视口预览", icon: Globe },
  { kind: "side-qa", label: "Side Question", sub: "不打断主线的并行追问", icon: MessageSquarePlus },
  { kind: "fork-lab", label: "Fork Lab", sub: "双时间线回滚与 A/B 分叉对比", icon: GitFork },
  { kind: "plugins", label: "Plugins", sub: "MCP 与技能管理", icon: Plug, hasChevron: true },
];

function kindIcon(kind: DockTabKind) {
  switch (kind) {
    case "review": return <FileDiff size={13} />;
    case "file": return <FileCode2 size={13} />;
    case "terminal": return <TerminalIcon size={13} />;
    case "browser": return <Globe size={13} />;
    case "side-qa": return <MessageSquarePlus size={13} />;
    case "fork-lab": return <GitFork size={13} />;
    case "plugins": return <Plug size={13} />;
    case "app-preview": return <Globe size={13} />;
    default: return <Search size={13} />;
  }
}

function DockLauncher({ tab, isFocused }: { tab: DockTab; isFocused: boolean }) {
  const [query, setQuery] = useState("");
  const [selectedIdx, setSelectedIdx] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const updateDockTab = useUi((s) => s.updateDockTab);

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

  const openItem = (kind: DockTabKind) => {
    const labels: Record<DockTabKind, string> = {
      launcher: "New Pane",
      review: "Review",
      file: "Open File",
      terminal: "Terminal",
      browser: "Browser",
      "side-qa": "Side Question",
      "fork-lab": "Fork Lab",
      plugins: "Plugins",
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
  const [fallbackFiles, setFallbackFiles] = useState<BrowseItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [initializingGit, setInitializingGit] = useState(false);
  const [err, setErr] = useState("");
  const [filter, setFilter] = useState("");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [commitOpen, setCommitOpen] = useState(false);
  const [commitMsg, setCommitMsg] = useState("");
  const [committing, setCommitting] = useState(false);
  const [revertingPath, setRevertingPath] = useState<string | null>(null);
  const splitDockPane = useUi((s) => s.splitDockPane);
  const updateDockTab = useUi((s) => s.updateDockTab);
  const setPrefillText = useUi((s) => s.setPrefillText);

  const load = async () => {
    setLoading(true);
    setErr("");
    try {
      const res = await getJson<GitDiffPayload>("/api/git/diff");
      setData(res);
      if (!res.is_git) {
        const browse = await getJson<BrowsePayload>("/api/browse?files=1").catch(() => null);
        setFallbackFiles(browse?.files || []);
      }
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "加载 Git Diff 失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(); }, [tab.reloadSeq]);

  const initGitRepo = async () => {
    setInitializingGit(true);
    try {
      const res = await postJson<{ exit_code: number; stderr: string }>("/api/terminal/run", { command: "git init" });
      if (res.exit_code === 0) {
        toast("已初始化 Git 仓库");
        await load();
      } else {
        toast(res.stderr || "git init 失败");
      }
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "git init 失败");
    } finally {
      setInitializingGit(false);
    }
  };

  const filteredFiles = useMemo(() => {
    const list = data?.files || [];
    const q = filter.trim().toLowerCase();
    return q ? list.filter((f) => f.path.toLowerCase().includes(q)) : list;
  }, [data, filter]);

  const allCollapsed = filteredFiles.length > 0 && filteredFiles.every((f) => collapsed[f.path]);
  const toggleCollapseAll = () => {
    const next: Record<string, boolean> = {};
    if (!allCollapsed) {
      for (const f of filteredFiles) next[f.path] = true;
    }
    setCollapsed(next);
  };

  const askAiReview = () => {
    if (!data?.files.length) return;
    const summary = data.files
      .slice(0, 12)
      .map((f) => `- [${f.status}] ${f.path} (+${f.additions} / -${f.deletions})`)
      .join("\n");
    setPrefillText(`请帮我 Review 当前工作区的 Git 改动，指出潜在 Bug、边界问题与改进建议：\n${summary}\n`);
    toast("已将变更摘要填入对话输入框");
  };

  const handleRevertFile = (path: string) => {
    askConfirm(`确定撤销文件「${path}」的未提交改动吗？未跟踪文件将被删除。`, async () => {
      setRevertingPath(path);
      try {
        await postJson("/api/git/revert", { path });
        toast(`已撤销 ${path}`);
        await load();
      } catch (e: unknown) {
        toast(e instanceof Error ? e.message : "撤销失败");
      } finally {
        setRevertingPath(null);
      }
    });
  };

  const handleCommit = async (e: React.FormEvent) => {
    e.preventDefault();
    const msg = commitMsg.trim();
    if (!msg || committing) return;
    setCommitting(true);
    try {
      await postJson("/api/git/commit", { message: msg });
      setCommitMsg("");
      setCommitOpen(false);
      toast("✓ 已提交当前工作区改动");
      await load();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "提交失败");
    } finally {
      setCommitting(false);
    }
  };

  return (
    <div className="codex-review">
      <div className="codex-subbar">
        <span className="codex-branch-pill">
          <GitBranch size={12} />
          <span>{data?.is_git ? (data.branch || "HEAD") : "未初始化 Git"}</span>
        </span>
        {data?.is_git && (
          <span className="codex-diff-stats">
            <span className="diff-add">+{data.total_additions}</span>
            <span className="diff-del">-{data.total_deletions}</span>
            <span className="diff-cnt">{data.files.length} 文件</span>
          </span>
        )}
        <div style={{ marginLeft: "auto", display: "inline-flex", gap: 3 }}>
          {data?.is_git && data.files.length > 0 && (
            <>
              <button type="button" className="codex-mini-btn" onClick={toggleCollapseAll}>
                {allCollapsed ? "展开" : "折叠"}
              </button>
              <button type="button" className={`codex-mini-btn${commitOpen ? " active" : ""}`} onClick={() => setCommitOpen((v) => !v)} title="一键提交全部改动">
                提交
              </button>
              <button type="button" className="codex-mini-btn primary" onClick={askAiReview} title="发给 AI 做代码审查">
                AI 审阅
              </button>
            </>
          )}
          <button type="button" className="codex-mini-btn" onClick={() => void load()} title="刷新变更">
            <RefreshCw size={12} className={loading ? "spin" : ""} />
          </button>
        </div>
      </div>

      {commitOpen && data?.is_git && data.files.length > 0 && (
        <form className="codex-inline-form" onSubmit={handleCommit}>
          <input
            value={commitMsg}
            onChange={(e) => setCommitMsg(e.target.value)}
            placeholder="输入 Commit Message（如 feat: optimize rust core）"
            autoFocus
          />
          <div className="codex-inline-form-acts">
            <button type="button" className="codex-mini-btn" onClick={() => setCommitOpen(false)}>取消</button>
            <button type="submit" className="codex-mini-btn primary" disabled={committing || !commitMsg.trim()}>
              {committing ? "提交中…" : "确认提交"}
            </button>
          </div>
        </form>
      )}

      {data?.is_git && data.files.length > 1 && (
        <div className="codex-filter-bar">
          <Search size={13} />
          <input
            type="text"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="过滤变更文件路径…"
          />
        </div>
      )}

      {err && <div className="dock-err">{err}</div>}
      <div className="codex-review-body">
        {loading && !data ? (
          <div className="dock-empty">正在读取工作区变更…</div>
        ) : !data?.is_git ? (
          <div>
            <div className="dock-empty" style={{ paddingBottom: 14 }}>
              当前目录（<code>{data?.cwd || "workspace"}</code>）尚未启用 Git 版本控制。
              <div style={{ marginTop: 10, display: "flex", justifyContent: "center", gap: 8 }}>
                <button type="button" className="codex-mini-btn primary" onClick={() => void initGitRepo()} disabled={initializingGit}>
                  {initializingGit ? "初始化中…" : "一键 git init 启用审阅"}
                </button>
                <button type="button" className="codex-mini-btn" onClick={() => updateDockTab(tab.id, { kind: "file", title: "Open File" })}>
                  浏览工作区文件
                </button>
              </div>
            </div>
            {fallbackFiles.length > 0 && (
              <div className="dock-file-list">
                <div className="codex-section-cap">当前目录文件（点击查看或编辑）</div>
                {fallbackFiles.slice(0, 15).map((f) => (
                  <button
                    key={f.path}
                    type="button"
                    className="dock-file-row"
                    onClick={() => updateDockTab(tab.id, { kind: "file", title: f.name, payload: f.path })}
                  >
                    <FileCode2 size={14} className="dock-file-ic" />
                    <span className="dock-file-name">{f.name}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : filteredFiles.length === 0 ? (
          <div className="dock-empty">
            {data.files.length === 0 ? (
              <>
                工作区干净，暂无未提交改动。<br />
                <span>AI 修改文件后会自动同步显示在这里 · <code>Ctrl+J</code> 开关终端</span>
              </>
            ) : (
              "没有匹配的变更文件"
            )}
          </div>
        ) : (
          filteredFiles.map((f) => {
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
                    className="codex-mini-btn danger"
                    title="撤销此文件的未提交改动"
                    disabled={revertingPath === f.path}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleRevertFile(f.path);
                    }}
                  >
                    <RotateCcw size={11} />
                  </button>
                  <button
                    type="button"
                    className="codex-mini-btn"
                    title="在相邻分屏打开并编辑此文件"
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

function parsePathAndLine(raw: string): { cleanPath: string; line: number | null } {
  const mHash = raw.match(/^(.*)#L(\d+)(?:-L?\d+)?$/i);
  if (mHash) return { cleanPath: mHash[1], line: Number(mHash[2]) || null };
  const mColon = raw.match(/^(.*):(\d+)(?::\d+)?$/);
  if (mColon && !/^[A-Za-z]$/.test(mColon[1])) {
    return { cleanPath: mColon[1], line: Number(mColon[2]) || null };
  }
  return { cleanPath: raw, line: null };
}

function DockFilePane({ tab }: { tab: DockTab }) {
  const updateDockTab = useUi((s) => s.updateDockTab);
  const splitDockPane = useUi((s) => s.splitDockPane);
  const [dir, setDir] = useState("");
  const [listing, setListing] = useState<BrowsePayload | null>(null);
  const [file, setFile] = useState<FileReadPayload | null>(null);
  const [highlightLine, setHighlightLine] = useState<number | null>(null);
  const codeViewRef = useRef<HTMLDivElement>(null);
  const [editing, setEditing] = useState(false);
  const [mdPreview, setMdPreview] = useState(true);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [filter, setFilter] = useState("");
  const [creatingFile, setCreatingFile] = useState(false);
  const [newFileName, setNewFileName] = useState("");
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");

  const loadDir = async (target = "") => {
    setLoading(true);
    setErr("");
    setFile(null);
    setEditing(false);
    try {
      const q = target ? `?path=${encodeURIComponent(target)}&files=1` : "?files=1";
      const data = await getJson<BrowsePayload>(`/api/browse${q}`);
      setListing(data);
      setDir(data.path || data.current || target);
      updateDockTab(tab.id, { payload: undefined, title: "Open File" });
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "读取目录失败");
    } finally {
      setLoading(false);
    }
  };

  const openFile = async (rawPath: string) => {
    const { cleanPath, line } = parsePathAndLine(rawPath);
    setLoading(true);
    setErr("");
    setEditing(false);
    setHighlightLine(line);
    try {
      const data = await getJson<FileReadPayload>(`/api/file/read?path=${encodeURIComponent(cleanPath)}`);
      if (data.is_dir) {
        await loadDir(data.path);
        return;
      }
      setFile(data);
      setDraft(data.content);
      setMdPreview(/\.(?:md|markdown|mdx)$/i.test(data.name || "") && !line);
      updateDockTab(tab.id, { title: data.name || "File", payload: line ? `${data.path}:${line}` : data.path });
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "读取文件失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!highlightLine || !file || editing) return;
    requestAnimationFrame(() => {
      const el = codeViewRef.current?.querySelector(`[data-line="${highlightLine}"]`);
      if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
    });
  }, [highlightLine, file, editing]);

  useEffect(() => {
    if (tab.payload) void openFile(tab.payload);
    else void loadDir("");
  }, [tab.payload, tab.reloadSeq]);

  const handleSave = async () => {
    if (!file) return;
    setSaving(true);
    try {
      await postJson("/api/file/write", { path: file.path, content: draft });
      setFile({ ...file, content: draft, size: new Blob([draft]).size });
      setEditing(false);
      toast(`已保存 ${file.name}`);
      const rev = useUi.getState().dockTabs.find((t) => t.kind === "review");
      if (rev) useUi.getState().updateDockTab(rev.id, { reloadSeq: (rev.reloadSeq || 0) + 1 });
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : "保存文件失败");
    } finally {
      setSaving(false);
    }
  };

  const handleCreateFile = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newFileName.trim();
    if (!name) return;
    const targetPath = dir ? `${dir}/${name}` : name;
    try {
      await postJson("/api/file/write", { path: targetPath, content: "" });
      setNewFileName("");
      setCreatingFile(false);
      toast(`已创建 ${name}`);
      await openFile(targetPath);
    } catch (err: unknown) {
      toast(err instanceof Error ? err.message : "创建文件失败");
    }
  };

  if (file) {
    const isHtml = /\.(?:html?|htm)$/i.test(file.name);
    const isMd = /\.(?:md|markdown|mdx)$/i.test(file.name);
    return (
      <div className="dock-file-view">
        <div className="codex-subbar">
          <button type="button" className="codex-mini-btn" onClick={() => void loadDir(dir)}>← 目录</button>
          <span className="dock-subbar-path" title={file.path}>{file.name}</span>
          <span className="dock-subbar-meta">{(file.size / 1024).toFixed(1)}K</span>
          {!file.binary && (
            <>
              {isMd && !editing && (
                <button
                  type="button"
                  className="codex-mini-btn"
                  onClick={() => setMdPreview((v) => !v)}
                  title={mdPreview ? "切换到 Markdown 源码" : "切换到 Markdown 渲染预览"}
                >
                  <Eye size={12} /> {mdPreview ? "源码" : "预览"}
                </button>
              )}
              {isHtml && (
                <button
                  type="button"
                  className="codex-mini-btn"
                  onClick={() => splitDockPane(tab.id, "app-preview", editing ? draft : file.content)}
                  title="在相邻分屏渲染网页预览"
                >
                  <Eye size={12} /> 预览
                </button>
              )}
              <button
                type="button"
                className="codex-mini-btn"
                onClick={() => {
                  void navigator.clipboard?.writeText(editing ? draft : file.content);
                  toast("已复制文件内容");
                }}
                title="复制内容"
              >
                <Copy size={12} />
              </button>
              {editing ? (
                <>
                  <button type="button" className="codex-mini-btn" onClick={() => { setDraft(file.content); setEditing(false); }}>
                    取消
                  </button>
                  <button type="button" className="codex-mini-btn primary" onClick={() => void handleSave()} disabled={saving}>
                    {saving ? <Loader2 size={12} className="spin" /> : <Save size={12} />} 保存
                  </button>
                </>
              ) : (
                <button type="button" className="codex-mini-btn" onClick={() => { setDraft(file.content); setEditing(true); }}>
                  <Edit3 size={12} /> 编辑
                </button>
              )}
            </>
          )}
        </div>
        {file.binary ? (
          <div className="dock-empty">二进制文件，暂不支持文本预览</div>
        ) : editing ? (
          <textarea
            className="dock-code-editor"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            spellCheck={false}
          />
        ) : isMd && mdPreview ? (
          <div className="dock-md-preview">
            <Markdown text={file.content} />
          </div>
        ) : (
          <div className="dock-code-lines" ref={codeViewRef}>
            {file.content.split("\n").map((ln, idx) => {
              const num = idx + 1;
              return (
                <div key={num} data-line={num} className={`dock-code-row${highlightLine === num ? " hl" : ""}`}>
                  <span className="dock-code-ln">{num}</span>
                  <span className="dock-code-txt">{ln || " "}</span>
                </div>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  const q = filter.trim().toLowerCase();
  const normDirs: BrowseItem[] = (listing?.dirs || []).map((d) => {
    if (typeof d === "string") {
      const cleaned = d.replace(/[\\/]+$/, "");
      return { path: d, name: cleaned.split(/[\\/]/).pop() || d };
    }
    return d;
  });
  const dirs = normDirs.filter((d) => !q || d.name.toLowerCase().includes(q));
  const files = (listing?.files || []).filter((f) => !q || f.name.toLowerCase().includes(q));

  return (
    <div className="dock-file-browser">
      <div className="codex-subbar">
        <FolderOpen size={13} />
        <span className="dock-subbar-path" title={dir}>{dir || "工作区"}</span>
        <button type="button" className="codex-mini-btn" onClick={() => setCreatingFile((v) => !v)} title="新建文件">
          <FilePlus2 size={12} /> 新建
        </button>
        {listing?.parent && listing.parent !== dir && (
          <button type="button" className="codex-mini-btn" onClick={() => void loadDir(listing.parent || "")}>上级</button>
        )}
        <button type="button" className="codex-mini-btn" onClick={() => void loadDir(dir)} title="刷新目录">
          <RefreshCw size={12} className={loading ? "spin" : ""} />
        </button>
      </div>
      <div className="codex-filter-bar">
        <Search size={13} />
        <input type="text" value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="搜索当前目录文件或文件夹…" />
      </div>
      {creatingFile && (
        <form className="codex-inline-form" onSubmit={handleCreateFile}>
          <input
            value={newFileName}
            onChange={(e) => setNewFileName(e.target.value)}
            placeholder="输入新文件名（如 notes.md 或 src/demo.rs）"
            autoFocus
          />
          <div className="codex-inline-form-acts">
            <button type="button" className="codex-mini-btn" onClick={() => setCreatingFile(false)}>取消</button>
            <button type="submit" className="codex-mini-btn primary">创建并打开</button>
          </div>
        </form>
      )}
      {err && <div className="dock-err">{err}</div>}
      <div className="dock-file-list">
        {loading && <div className="dock-empty">加载中…</div>}
        {!loading && dirs.map((d) => (
          <button key={d.path} type="button" className="dock-file-row" onClick={() => void loadDir(d.path)}>
            <Folder size={14} className="dock-file-ic dir" />
            <span className="dock-file-name">{d.name}</span>
            <ChevronRight size={13} className="dock-file-chev" />
          </button>
        ))}
        {!loading && files.map((f) => (
          <button key={f.path} type="button" className="dock-file-row" onClick={() => void openFile(f.path)}>
            <FileCode2 size={14} className="dock-file-ic" />
            <span className="dock-file-name">{f.name}</span>
            {typeof f.size === "number" && (
              <span className="dock-file-size">{f.size < 1024 ? `${f.size}B` : `${(f.size / 1024).toFixed(1)}K`}</span>
            )}
          </button>
        ))}
        {!loading && !(dirs.length || files.length) && (
          <div className="dock-empty">{q ? "没有匹配的文件" : "当前目录为空"}</div>
        )}
      </div>
    </div>
  );
}

const QUICK_CMDS = ["git status", "dir", "cargo test", "git diff --stat"];

function DockTerminalPane() {
  const [cmd, setCmd] = useState("");
  const [running, setRunning] = useState(false);
  const [entries, setEntries] = useState<TermEntry[]>([]);
  const [history, setHistory] = useState<string[]>([]);
  const [histIdx, setHistIdx] = useState(-1);
  const [cwd, setCwd] = useState("");
  const outRef = useRef<HTMLDivElement>(null);

  const execCommand = async (rawCmd: string) => {
    const trimmed = rawCmd.trim();
    if (!trimmed || running) return;
    if (trimmed === "clear" || trimmed === "cls") {
      setEntries([]);
      setCmd("");
      return;
    }
    setRunning(true);
    setCmd("");
    setHistory((prev) => (prev[prev.length - 1] === trimmed ? prev : [...prev, trimmed]));
    setHistIdx(-1);

    // 支持 cd <dir> 切换会话目录
    const cdMatch = /^cd\s+(.+)$/i.exec(trimmed);
    const actualCmd = cdMatch ? `cd ${cdMatch[1]} && cd` : trimmed;

    try {
      const res = await postJson<{ stdout: string; stderr: string; exit_code: number; cwd: string; duration_ms: number }>(
        "/api/terminal/run",
        { command: actualCmd, cwd: cwd || undefined },
      );
      if (cdMatch && res.exit_code === 0 && res.stdout?.trim()) {
        const nextDir = res.stdout.trim().split(/\r?\n/).pop()?.trim();
        if (nextDir) setCwd(nextDir);
      } else if (res.cwd && !cwd) {
        setCwd(res.cwd);
      }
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

  const onInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowUp") {
      if (!history.length) return;
      e.preventDefault();
      const next = histIdx < 0 ? history.length - 1 : Math.max(0, histIdx - 1);
      setHistIdx(next);
      setCmd(history[next]);
    } else if (e.key === "ArrowDown") {
      if (histIdx < 0) return;
      e.preventDefault();
      const next = histIdx + 1;
      if (next >= history.length) {
        setHistIdx(-1);
        setCmd("");
      } else {
        setHistIdx(next);
        setCmd(history[next]);
      }
    }
  };

  return (
    <div className="dock-term">
      <div className="codex-subbar">
        <TerminalIcon size={13} />
        <span className="dock-subbar-path" title={cwd}>{cwd || "当前工作区终端"}</span>
        {entries.length > 0 && (
          <>
            <button
              type="button"
              className="codex-mini-btn"
              onClick={() => {
                const text = entries.map((e) => `$ ${e.cmd}\n${e.stdout}${e.stderr}`).join("\n\n");
                void navigator.clipboard?.writeText(text);
                toast("已复制终端输出");
              }}
              title="复制全部输出"
            >
              <Copy size={11} />
            </button>
            <button type="button" className="codex-mini-btn" onClick={() => setEntries([])}>清空</button>
          </>
        )}
      </div>
      <div className="codex-chip-bar">
        {QUICK_CMDS.map((q) => (
          <button key={q} type="button" className="codex-chip" disabled={running} onClick={() => void execCommand(q)}>
            {q}
          </button>
        ))}
      </div>
      <div className="dock-term-out" ref={outRef}>
        {entries.length === 0 && (
          <div className="dock-term-welcome">
            点击上方快捷命令或直接输入命令回车执行；支持 <code>↑ / ↓</code> 调取历史命令与 <code>cd</code> 切换目录。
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
      <form className="dock-term-form" onSubmit={(e) => { e.preventDefault(); void execCommand(cmd); }}>
        <span className="dock-term-prompt">$</span>
        <input
          type="text"
          value={cmd}
          onChange={(e) => setCmd(e.target.value)}
          onKeyDown={onInputKeyDown}
          placeholder="输入命令后回车（↑/↓ 历史命令）…"
          disabled={running}
        />
        <button type="submit" className="codex-mini-btn primary" disabled={running || !cmd.trim()}>
          {running ? <Loader2 size={12} className="spin" /> : <Play size={12} />}
        </button>
      </form>
    </div>
  );
}

const PORT_PRESETS = ["http://localhost:3000", "http://localhost:5173", "http://localhost:8000", "http://localhost:8080"];

function DockBrowserPane({ tab }: { tab: DockTab }) {
  const updateDockTab = useUi((s) => s.updateDockTab);
  const initialUrl = tab.payload && !tab.payload.startsWith(window.location.origin) ? tab.payload : "";
  const [input, setInput] = useState(initialUrl);
  const [url, setUrl] = useState(initialUrl);
  const [hist, setHist] = useState<string[]>(initialUrl ? [initialUrl] : []);
  const [histPos, setHistPos] = useState(initialUrl ? 0 : -1);
  const [viewport, setViewport] = useState<"desktop" | "tablet" | "mobile">("desktop");
  const [frameKey, setFrameKey] = useState(0);
  const [err, setErr] = useState("");

  const goUrl = (rawInput: string, pushHistory = true) => {
    const raw = rawInput.trim();
    if (!raw) return;
    const normalized = /^https?:\/\//i.test(raw) ? raw : `http://${raw}`;
    if (normalized.startsWith(window.location.origin)) {
      setErr("为避免无限套娃，不能在内置浏览器中嵌套当前控制台自身。请输入其他端口或网址（如 http://localhost:3000）。");
      return;
    }
    setErr("");
    setUrl(normalized);
    setInput(normalized);
    setFrameKey((k) => k + 1);
    if (pushHistory) {
      const nextHist = [...hist.slice(0, histPos + 1), normalized];
      setHist(nextHist);
      setHistPos(nextHist.length - 1);
    }
    updateDockTab(tab.id, { payload: normalized, title: normalized.replace(/^https?:\/\//i, "").slice(0, 22) });
  };

  const goBack = () => {
    if (histPos <= 0) return;
    const target = hist[histPos - 1];
    setHistPos(histPos - 1);
    goUrl(target, false);
  };

  const goForward = () => {
    if (histPos >= hist.length - 1) return;
    const target = hist[histPos + 1];
    setHistPos(histPos + 1);
    goUrl(target, false);
  };

  const frameWidth = viewport === "mobile" ? "390px" : viewport === "tablet" ? "768px" : "100%";

  return (
    <div className="dock-browser">
      <form className="codex-subbar" onSubmit={(e) => { e.preventDefault(); goUrl(input, true); }}>
        <button type="button" className="codex-mini-btn" disabled={histPos <= 0} onClick={goBack} title="后退">
          <ArrowLeft size={12} />
        </button>
        <button type="button" className="codex-mini-btn" disabled={histPos >= hist.length - 1} onClick={goForward} title="前进">
          <ArrowRight size={12} />
        </button>
        <input
          className="dock-url-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="输入网址或本地服务（如 localhost:3000）"
        />
        {url && (
          <>
            <button
              type="button"
              className={`codex-mini-btn${viewport === "desktop" ? " active" : ""}`}
              onClick={() => setViewport("desktop")}
              title="桌面自适应宽度"
            >
              <Laptop size={12} />
            </button>
            <button
              type="button"
              className={`codex-mini-btn${viewport === "tablet" ? " active" : ""}`}
              onClick={() => setViewport("tablet")}
              title="平板视口 (768px)"
            >
              <Tablet size={12} />
            </button>
            <button
              type="button"
              className={`codex-mini-btn${viewport === "mobile" ? " active" : ""}`}
              onClick={() => setViewport("mobile")}
              title="手机视口 (390px)"
            >
              <Smartphone size={12} />
            </button>
            <button type="button" className="codex-mini-btn" onClick={() => setFrameKey((k) => k + 1)} title="刷新">
              <RefreshCw size={12} />
            </button>
            <a className="codex-mini-btn" href={url} target="_blank" rel="noreferrer" title="新窗口打开">
              <ExternalLink size={12} />
            </a>
          </>
        )}
      </form>
      {err && <div className="dock-err">{err}</div>}
      {url ? (
        <div className="dock-browser-stage">
          <iframe
            key={frameKey}
            className="dock-browser-frame"
            style={{ width: frameWidth, maxWidth: "100%" }}
            src={url}
            title="Browser Preview"
            sandbox="allow-scripts allow-same-origin allow-forms allow-popups"
          />
        </div>
      ) : (
        <div className="dock-empty">
          <div>在上方输入任意本地开发服务地址或外部链接回车即可实时预览：</div>
          <div className="codex-chip-bar" style={{ justifyContent: "center", borderBottom: "none", marginTop: 12 }}>
            {PORT_PRESETS.map((p) => (
              <button key={p} type="button" className="codex-chip" onClick={() => goUrl(p, true)}>
                {p.replace("http://", "")}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

const QA_PROMPTS = ["解释一下刚才报错的原因", "给这段代码写个简短单元测试示例", "对比这两种方案的优缺点"];

function DockSideQaPane() {
  const model = useConsole((s) => s.settings.model);
  const setPrefillText = useUi((s) => s.setPrefillText);
  const [msgs, setMsgs] = useState<SideQaMsg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [sessionId, setSessionId] = useState(() => `side-${Date.now().toString(36)}`);
  const listRef = useRef<HTMLDivElement>(null);

  const sendText = async (rawText: string) => {
    const text = rawText.trim();
    if (!text || busy) return;
    setInput("");
    const nextHistory: SideQaMsg[] = [...msgs, { role: "user", content: text }];
    setMsgs(nextHistory);
    setBusy(true);
    try {
      const data = await postJson<{ reply?: string; error?: string }>("/api/chat", {
        messages: nextHistory.map((m) => ({ role: m.role, content: m.content })),
        thread_id: sessionId,
        model: model || undefined,
        mode: "ask",
        request_id: `side-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      });
      const reply = data?.reply || data?.error || "（无回复）";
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

  const clearQa = () => {
    setMsgs([]);
    setSessionId(`side-${Date.now().toString(36)}`);
  };

  return (
    <div className="dock-qa">
      <div className="codex-subbar">
        <MessageSquarePlus size={13} />
        <span className="dock-subbar-path">并行侧边追问（独立上下文）</span>
        {msgs.length > 0 && (
          <button type="button" className="codex-mini-btn" onClick={clearQa} title="清空侧边追问">
            <Trash2 size={11} /> 清空
          </button>
        )}
      </div>
      <div className="dock-qa-list" ref={listRef}>
        {msgs.length === 0 && (
          <div className="dock-empty">
            <div>随时在这里快速查概念、问语法或验证想法，完全不污染左侧主对话上下文。</div>
            <div className="codex-chip-bar" style={{ justifyContent: "center", borderBottom: "none", marginTop: 12 }}>
              {QA_PROMPTS.map((p) => (
                <button key={p} type="button" className="codex-chip" onClick={() => void sendText(p)}>
                  {p}
                </button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m, idx) => (
          <div key={idx} className={`dock-qa-msg ${m.role}`}>
            <div className="dock-qa-role">
              <span>{m.role === "user" ? "你" : "小E"}</span>
              {m.role === "assistant" && (
                <button
                  type="button"
                  className="codex-mini-btn"
                  onClick={() => {
                    setPrefillText(`> ${m.content.slice(0, 300).replace(/\n/g, "\n> ")}\n\n`);
                    toast("已引用到主对话输入框");
                  }}
                >
                  引用到主对话
                </button>
              )}
            </div>
            <div className="dock-qa-text">
              {m.role === "assistant" ? <Markdown text={m.content} /> : m.content}
            </div>
          </div>
        ))}
        {busy && <div className="dock-qa-thinking"><Loader2 size={13} className="spin" /> 思考中…</div>}
      </div>
      <form className="dock-qa-form" onSubmit={(e) => { e.preventDefault(); void sendText(input); }}>
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="输入侧边追问后回车…"
          disabled={busy}
        />
        <button type="submit" className="codex-mini-btn primary" disabled={busy || !input.trim()}>发送</button>
      </form>
    </div>
  );
}

function DockAppPreviewPane({ tab }: { tab: DockTab }) {
  const [showCode, setShowCode] = useState(false);
  const [reloadTick, setReloadTick] = useState(0);
  const [copied, setCopied] = useState(false);
  const html = tab.payload || "";

  const handleCopy = () => {
    void navigator.clipboard?.writeText(html).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    }).catch(() => {});
  };

  const handleOpenExternal = () => {
    const blob = new Blob([html], { type: "text/html;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener,noreferrer");
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  };

  return (
    <div className="dock-browser">
      <div className="codex-subbar">
        <Globe size={13} />
        <span className="dock-subbar-path">{tab.title || "应用实时预览"}</span>
        <button type="button" className="codex-mini-btn" onClick={handleCopy} title="复制 HTML">
          {copied ? "已复制" : "复制"}
        </button>
        <button type="button" className="codex-mini-btn" onClick={() => setShowCode((v) => !v)}>
          {showCode ? "预览" : "源码"}
        </button>
        <button type="button" className="codex-mini-btn" onClick={() => setReloadTick((k) => k + 1)} title="重新加载">
          <RefreshCw size={12} />
        </button>
        <button type="button" className="codex-mini-btn" onClick={handleOpenExternal} title="新窗口全屏打开">
          <ExternalLink size={12} />
        </button>
      </div>
      {showCode ? (
        <pre className="dock-code-preview"><code>{html}</code></pre>
      ) : (
        <iframe
          key={`${tab.reloadSeq || 1}-${reloadTick}`}
          className="dock-browser-frame"
          srcDoc={html}
          title={tab.title || "App Preview"}
          sandbox="allow-scripts allow-same-origin allow-forms allow-modals"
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
        {pane.kind === "fork-lab" && <DockForkLabPane />}
        {pane.kind === "plugins" && <DockPluginsPane />}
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

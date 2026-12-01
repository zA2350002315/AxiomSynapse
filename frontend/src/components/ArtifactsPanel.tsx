import { useEffect, useMemo, useState } from "react";
import { fetchArtifacts, deleteArtifact } from "../lib/api";
import { useUi, toast } from "../store/ui";
import { useConsole } from "../store/console";
import type { Artifact, ArtifactsResponse } from "../types";
import { AppRenderer } from "./AppRenderer";
import { Skeleton } from "./ui";
import { Layers, ListTodo, Download, Trash2, X, Copy, Check, Clock, CheckSquare, Square, XCircle } from "../lib/icons";

/* ================= 产物面板（精致版 + 批量操作） ================= */

const TYPE_META: Record<string, { icon: string; label: string; color: string }> = {
  image: { icon: "🖼", label: "图片", color: "#e07aa0" },
  file:  { icon: "📄", label: "文档", color: "#7c9eff" },
  code:  { icon: "💻", label: "代码", color: "#b48ead" },
  app:   { icon: "⚡", label: "应用", color: "#1f9d61" },
  text:  { icon: "📝", label: "其他", color: "#9b8a92" },
};

function relTime(ts: number): string {
  if (!ts) return "";
  const d = Date.now() / 1000 - ts;
  if (d < 60) return "刚刚";
  if (d < 3600) return Math.floor(d / 60) + "分钟前";
  if (d < 86400) return Math.floor(d / 3600) + "小时前";
  return new Date(ts * 1000).toLocaleDateString("zh-CN");
}

function shortId(id: string): string {
  return id.length > 10 ? id.slice(0, 6) + "…" + id.slice(-4) : id;
}

function fmtSize(bytes?: number): string {
  if (!bytes) return "";
  if (bytes < 1024) return bytes + "B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + "KB";
  return (bytes / 1024 / 1024).toFixed(1) + "MB";
}

/* ===== 产物卡片 ===== */
function ArtifactCard({ a, view, selectMode, selected, onToggleSelect, onOpen, onDelete, deleting }: {
  a: Artifact; view: "grid" | "list"; selectMode: boolean; selected: boolean;
  onToggleSelect: () => void; onOpen: () => void; onDelete: () => void; deleting: boolean;
}) {
  const meta = TYPE_META[a.type] || TYPE_META.text;
  const [copied, setCopied] = useState(false);

  const handleCopy = (e: React.MouseEvent) => {
    e.stopPropagation();
    navigator.clipboard.writeText(a.meta?.snippet || "").then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  };

  const handleDownload = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (a.type === "file") window.open("/api/artifacts/file/" + a.id, "_blank");
    else if (a.type === "code" && a.uri) window.open(a.uri, "_blank");
  };

  const handleClick = () => {
    if (selectMode) { onToggleSelect(); return; }
    onOpen();
  };

  if (view === "list") {
    return (
      <div className={"art-item" + (selected ? " selected" : "")} onClick={handleClick}>
        {selectMode && (
          <span className="art-select-box" onClick={(e) => { e.stopPropagation(); onToggleSelect(); }}>
            {selected ? <CheckSquare size={15} /> : <Square size={15} />}
          </span>
        )}
        <span className="art-item-icon" style={{ color: meta.color }}>{meta.icon}</span>
        <div className="art-item-body">
          <div className="art-item-name">{a.name}</div>
          <div className="art-item-meta">
            <span>{meta.label}</span>
            {a.meta?.size && <span>{fmtSize(a.meta.size)}</span>}
            <span>{relTime(a.created_at)}</span>
          </div>
        </div>
        {!selectMode && (
          <div className="art-item-actions">
            {(a.type === "file" || (a.type === "code" && a.uri)) && (
              <button className="art-icon-btn" onClick={handleDownload} title="下载"><Download size={13} /></button>
            )}
            {a.type === "code" && (
              <button className="art-icon-btn" onClick={handleCopy} title="复制">{copied ? <Check size={13} /> : <Copy size={13} />}</button>
            )}
            <button className="art-icon-btn del" onClick={(e) => { e.stopPropagation(); onDelete(); }} disabled={deleting} title="删除">
              <Trash2 size={13} />
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className={"art-card2 art-" + a.type + (selected ? " selected" : "")} onClick={handleClick}>
      {selectMode && (
        <span className="art-select-overlay" onClick={(e) => { e.stopPropagation(); onToggleSelect(); }}>
          {selected ? <CheckSquare size={18} /> : <Square size={18} />}
        </span>
      )}
      <div className="art-preview">
        {a.type === "image" && a.uri ? (
          <img src={a.uri} alt={a.name} loading="lazy" />
        ) : a.type === "code" ? (
          <pre className="art-preview-code">{a.meta?.snippet?.slice(0, 200) || "// 代码"}</pre>
        ) : a.type === "app" ? (
          <div className="art-preview-app">
            <span className="art-preview-app-icon">⚡</span>
            <span className="art-preview-app-label">可交互应用</span>
          </div>
        ) : a.type === "file" ? (
          <div className="art-preview-file">
            <span className="art-preview-file-icon">{a.meta?.ext ? a.meta.ext.toUpperCase() : "FILE"}</span>
          </div>
        ) : (
          <div className="art-preview-text">{meta.icon}</div>
        )}
        <span className="art-type-badge" style={{ background: meta.color }}>{meta.label}</span>
      </div>
      <div className="art-info">
        <div className="art-name" title={a.name}>{a.name}</div>
        <div className="art-sub">
          <span><Clock size={10} /> {relTime(a.created_at)}</span>
          {a.meta?.size && <span>{fmtSize(a.meta.size)}</span>}
        </div>
      </div>
      {!selectMode && (
        <div className="art-hover-actions">
          {(a.type === "file" || (a.type === "code" && a.uri)) && (
            <button className="art-hover-btn" onClick={handleDownload} title="下载"><Download size={12} /></button>
          )}
          <button className="art-hover-btn del" onClick={(e) => { e.stopPropagation(); onDelete(); }} disabled={deleting} title="删除">
            <Trash2 size={12} />
          </button>
        </div>
      )}
    </div>
  );
}

/* ===== 详情抽屉 ===== */
function DetailDrawer({ a, onClose }: { a: Artifact; onClose: () => void }) {
  const meta = TYPE_META[a.type] || TYPE_META.text;
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard.writeText(a.meta?.snippet || "").then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  };

  return (
    <div className="art-drawer-overlay" onClick={onClose}>
      <div className="art-drawer" onClick={(e) => e.stopPropagation()}>
        <div className="art-drawer-head">
          <div className="art-drawer-title">
            <span style={{ color: meta.color }}>{meta.icon}</span>
            <span>{a.name}</span>
          </div>
          <button className="art-drawer-close" onClick={onClose}><X size={16} /></button>
        </div>
        <div className="art-drawer-meta">
          <span className="art-drawer-tag" style={{ background: meta.color }}>{meta.label}</span>
          <span>{relTime(a.created_at)}</span>
          {a.meta?.size && <span>{fmtSize(a.meta.size)}</span>}
          {a.meta?.lang && <span>{a.meta.lang}</span>}
          <span className="art-drawer-thread">会话 {shortId(a.thread_id)}</span>
        </div>
        <div className="art-drawer-body">
          {a.type === "image" && a.uri && <img className="art-drawer-img" src={a.uri} alt={a.name} loading="lazy" />}
          {a.type === "code" && (
            <div className="art-drawer-code-wrap">
              <div className="art-drawer-code-actions">
                <button className="mini-btn" onClick={handleCopy}>
                  {copied ? <><Check size={12} /> 已复制</> : <><Copy size={12} /> 复制代码</>}
                </button>
                {a.uri && <a className="mini-btn" href={a.uri} download><Download size={12} /> 下载</a>}
              </div>
              <pre className="art-drawer-code">{a.meta?.snippet || "无代码内容"}</pre>
            </div>
          )}
          {a.type === "app" && typeof a.meta?.html === "string" && (
            <div className="art-drawer-app"><AppRenderer html={a.meta.html as string} title={a.name} /></div>
          )}
          {a.type === "file" && (
            <div className="art-drawer-file">
              <div className="art-drawer-file-icon">{a.meta?.ext ? a.meta.ext.toUpperCase() : "FILE"}</div>
              <div className="art-drawer-file-name">{a.name}</div>
              <a className="mini-btn primary" href={"/api/artifacts/file/" + a.id} download><Download size={12} /> 下载文件</a>
            </div>
          )}
          {a.type === "text" && <pre className="art-drawer-code">{a.meta?.snippet || a.name}</pre>}
        </div>
      </div>
    </div>
  );
}

/* ===== 主面板 ===== */
export default function ArtifactsPanel() {
  const [data, setData] = useState<ArtifactsResponse>({ items: [], categories: [], threads: [] });
  const [loading, setLoading] = useState(false);
  const [typeFilter, setTypeFilter] = useState("all");
  const [threadFilter, setThreadFilter] = useState("all");
  const [q, setQ] = useState("");
  const [scope, setScope] = useState<"current" | "all">("current");
  const [view, setView] = useState<"grid" | "list">("grid");
  const [sort, setSort] = useState<"time" | "name">("time");
  const [deleting, setDeleting] = useState<Set<string>>(new Set());
  const [detail, setDetail] = useState<Artifact | null>(null);
  const [selectMode, setSelectMode] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [batchDeleting, setBatchDeleting] = useState(false);
  const active = useConsole((s) => s.active);
  const openLightbox = useUi((s) => s.openLightbox);
  const askConfirm = useUi((s) => s.askConfirm);

  async function reload() {
    setLoading(true);
    const threadParam = scope === "current" ? active : threadFilter === "all" ? null : threadFilter;
    const d = await fetchArtifacts({ type: typeFilter === "all" ? null : typeFilter, thread_id: threadParam, q: q.trim() || null });
    setData(d);
    setLoading(false);
  }

  useEffect(() => {
    if (scope === "current" && !active) {
      setData({ items: [], categories: [], threads: [] });
      setLoading(false);
      return;
    }
    let cancelled = false;
    const t = setTimeout(async () => {
      setLoading(true);
      const threadParam = scope === "current" ? active : threadFilter === "all" ? null : threadFilter;
      const d = await fetchArtifacts({ type: typeFilter === "all" ? null : typeFilter, thread_id: threadParam, q: q.trim() || null });
      if (!cancelled) { setData(d); setLoading(false); }
    }, q.trim() ? 300 : 0);
    return () => { cancelled = true; clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typeFilter, threadFilter, q, scope, active]);

  const sortedItems = useMemo(() => {
    const items = [...data.items];
    if (sort === "time") items.sort((a, b) => b.created_at - a.created_at);
    else items.sort((a, b) => a.name.localeCompare(b.name));
    return items;
  }, [data.items, sort]);

  const allSelected = sortedItems.length > 0 && sortedItems.every((a) => selected.has(a.id));

  const toggleSelect = (id: string) => {
    setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  };

  const toggleSelectAll = () => {
    if (allSelected) setSelected(new Set());
    else setSelected(new Set(sortedItems.map((a) => a.id)));
  };

  const exitSelectMode = () => { setSelectMode(false); setSelected(new Set()); };

  async function handleDelete(id: string) {
    askConfirm("确认删除该产物？\n若文件位于项目目录内，将同时删除磁盘原文件，操作不可恢复。", async () => {
      setDeleting((s) => new Set(s).add(id));
      const ok = await deleteArtifact(id);
      setDeleting((s) => { const n = new Set(s); n.delete(id); return n; });
      if (ok) { if (detail?.id === id) setDetail(null); await reload(); }
      else toast("删除失败，请重试或查看服务端日志。");
    });
  }

  async function handleBatchDelete() {
    if (selected.size === 0) return;
    askConfirm(`确认删除选中的 ${selected.size} 个产物？\n操作不可恢复。`, async () => {
      setBatchDeleting(true);
      let success = 0;
      for (const id of selected) {
        const ok = await deleteArtifact(id);
        if (ok) success++;
      }
      setBatchDeleting(false);
      toast(`已删除 ${success}/${selected.size} 个产物`);
      exitSelectMode();
      await reload();
    });
  }

  const total = data.categories.reduce((s, c) => s + c.count, 0);
  const isCurrent = scope === "current";
  const showFilters = total > 0 || q.trim() !== "" || typeFilter !== "all" ||
    (!isCurrent && threadFilter !== "all");

  return (
    <div className="art-wrap2">
      {/* 工具栏 */}
      <div className="art-toolbar">
        <div className="art-scope2">
          <button className={"art-scope-btn2" + (isCurrent ? " on" : "")} onClick={() => setScope("current")}>当前会话</button>
          <button className={"art-scope-btn2" + (!isCurrent ? " on" : "")} onClick={() => setScope("all")}>资产库</button>
        </div>
        <div className="art-toolbar-right">
          {!selectMode ? (
            <>
              {sortedItems.length > 0 && <>
                <select className="art-sort" value={sort} onChange={(e) => setSort(e.target.value as "time" | "name")}>
                  <option value="time">按时间</option>
                  <option value="name">按名称</option>
                </select>
                <div className="art-view-toggle">
                  <button className={"art-view-btn" + (view === "grid" ? " on" : "")} onClick={() => setView("grid")} title="网格视图"><Layers size={13} /></button>
                  <button className={"art-view-btn" + (view === "list" ? " on" : "")} onClick={() => setView("list")} title="列表视图"><ListTodo size={13} /></button>
                </div>
              </>}
              {sortedItems.length > 0 && (
                <button className="art-select-btn" onClick={() => setSelectMode(true)} title="批量选择"><CheckSquare size={13} /></button>
              )}
            </>
          ) : (
            <>
              <button className="art-select-btn on" onClick={toggleSelectAll} title={allSelected ? "取消全选" : "全选"}>
                {allSelected ? <CheckSquare size={13} /> : <Square size={13} />}
              </button>
              <button className="art-select-btn" onClick={exitSelectMode} title="退出选择"><XCircle size={13} /></button>
            </>
          )}
        </div>
      </div>

      {/* 筛选条 */}
      {!selectMode && showFilters && (
        <div className="art-filter-bar">
          <div className="art-chips2">
            <button className={"art-chip2" + (typeFilter === "all" ? " on" : "")} onClick={() => setTypeFilter("all")}>全部 <em>{total}</em></button>
            {data.categories.map((c) => (
              <button key={c.type} className={"art-chip2" + (typeFilter === c.type ? " on" : "")} onClick={() => setTypeFilter(c.type)}>
                {TYPE_META[c.type]?.icon || "📦"} {c.label} <em>{c.count}</em>
              </button>
            ))}
          </div>
          <input className="art-search2" placeholder="搜索产物…" value={q} onChange={(e) => setQ(e.target.value)} />
          {!isCurrent && (
            <select className="art-thread2" value={threadFilter} onChange={(e) => setThreadFilter(e.target.value)}>
              <option value="all">全部会话</option>
              {data.threads.map((tid) => <option key={tid} value={tid}>{shortId(tid)}</option>)}
            </select>
          )}
        </div>
      )}

      {/* 内容 */}
      {loading && (
        <div className="art-skeleton-grid">
          {Array.from({ length: 6 }).map((_, i) => (
            <Skeleton key={i} variant="card" rows={2} />
          ))}
        </div>
      )}

      {!loading && sortedItems.length === 0 ? (
        <div className="art-empty2">
          <div className="art-empty-icon">📦</div>
          <div className="art-empty-title">还没有产物</div>
          <div className="art-empty-desc">
            {isCurrent && !active ? "选择一个会话查看产物" : "对话中触发生图、写文件、代码块或 ```app 应用时，会自动归集到这里"}
          </div>
        </div>
      ) : view === "grid" ? (
        <div className="art-grid2">
          {sortedItems.map((a) => (
            <ArtifactCard key={a.id} a={a} view="grid" selectMode={selectMode} selected={selected.has(a.id)}
              onToggleSelect={() => toggleSelect(a.id)} deleting={deleting.has(a.id)}
              onOpen={() => a.type === "image" && a.uri ? openLightbox(a.uri) : setDetail(a)}
              onDelete={() => handleDelete(a.id)} />
          ))}
        </div>
      ) : (
        <div className="art-list2">
          {sortedItems.map((a) => (
            <ArtifactCard key={a.id} a={a} view="list" selectMode={selectMode} selected={selected.has(a.id)}
              onToggleSelect={() => toggleSelect(a.id)} deleting={deleting.has(a.id)}
              onOpen={() => a.type === "image" && a.uri ? openLightbox(a.uri) : setDetail(a)}
              onDelete={() => handleDelete(a.id)} />
          ))}
        </div>
      )}

      {/* 批量操作栏 */}
      {selectMode && (
        <div className="art-batch-bar">
          <span className="art-batch-count">已选 {selected.size} 项</span>
          <div className="art-batch-actions">
            <button className="mini-btn" onClick={toggleSelectAll}>{allSelected ? "取消全选" : "全选"}</button>
            <button className="mini-btn danger" onClick={handleBatchDelete} disabled={selected.size === 0 || batchDeleting}>
              <Trash2 size={12} /> {batchDeleting ? "删除中…" : `删除 ${selected.size > 0 ? `(${selected.size})` : ""}`}
            </button>
          </div>
        </div>
      )}

      {/* 详情抽屉 */}
      {detail && <DetailDrawer a={detail} onClose={() => setDetail(null)} />}
    </div>
  );
}

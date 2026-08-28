import { useEffect, useState } from "react";
import { fetchArtifacts, deleteArtifact } from "../lib/api";
import { useUi, toast } from "../store/ui";
import { useConsole } from "../store/console";
import type { Artifact, ArtifactsResponse } from "../types";

/* ================= 产物登记册面板 =================
   两种范围：
   - 当前会话：仅展示当前 thread（active）产出的产物。
   - 资产库（全部）：跨所有会话的产物，支持 类型筛选 + 关键词 + 会话下拉。
   分类计数随范围/筛选实时联动（后端 categories 同参过滤）。
   每张卡片可删除（删除登记记录，并连带删除项目目录内的磁盘原文件，不可恢复）。 */

const TYPE_ICON: Record<string, string> = {
  image: "🖼",
  file: "📄",
  code: "💻",
  text: "📝",
};

function relTime(ts: number): string {
  if (!ts) return "";
  const d = Date.now() / 1000 - ts;
  if (d < 60) return "刚刚";
  if (d < 3600) return Math.floor(d / 60) + " 分钟前";
  if (d < 86400) return Math.floor(d / 3600) + " 小时前";
  return new Date(ts * 1000).toLocaleDateString("zh-CN");
}

function shortId(id: string): string {
  return id.length > 10 ? id.slice(0, 6) + "…" + id.slice(-4) : id;
}

function Card({
  a,
  onImg,
  onDelete,
  deleting,
}: {
  a: Artifact;
  onImg: (src: string) => void;
  onDelete: (id: string) => void;
  deleting: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className={"art-card art-" + a.type}>
      <div className="art-card-head">
        <span className="art-badge">
          {TYPE_ICON[a.type] || "📦"} {a.type_label}
        </span>
        <span className="art-head-right">
          {a.source && <span className="art-src" title={a.source}>@{a.source}</span>}
          <button
            className="art-del"
            title="删除该产物登记及其磁盘原文件（不可恢复）"
            disabled={deleting}
            onClick={() => onDelete(a.id)}
          >
            ✕
          </button>
        </span>
      </div>

      <div className="art-body">
        {a.type === "image" ? (
          a.uri ? (
            <img className="art-img" src={a.uri} alt={a.name} loading="lazy"
                 onClick={() => onImg(a.uri)} title="点击放大" />
          ) : (
            <div className="art-noimg">无图源</div>
          )
        ) : a.type === "file" ? (
          <a className="art-dl" href={"/api/artifacts/file/" + a.id} download>
            ⬇ 下载文件
            {a.meta?.ext ? <em className="art-ext"> {a.meta.ext}</em> : null}
          </a>
        ) : a.type === "code" ? (
          <div className="art-code-wrap">
            <button className="art-code-toggle" onClick={() => setOpen((v) => !v)}>
              {a.meta?.lang ? `<${a.meta.lang}>` : "代码"} · {open ? "收起" : "展开"}
            </button>
            {open && a.meta?.snippet ? (
              <pre className="art-code">{a.meta.snippet}</pre>
            ) : !open && a.meta?.snippet ? (
              <pre className="art-code art-code-mini">{a.meta.snippet.slice(0, 120)}</pre>
            ) : (
              <div className="art-noimg">无代码片段</div>
            )}
          </div>
        ) : (
          <div className="art-name-only">{a.name}</div>
        )}
      </div>

      <div className="art-foot" title={a.name}>
        <span className="art-name">{a.name}</span>
      </div>
      <div className="art-meta">
        <span title={"会话 " + a.thread_id}>💬 {shortId(a.thread_id)}</span>
        <span>{relTime(a.created_at)}</span>
      </div>
    </div>
  );
}

export default function ArtifactsPanel() {
  const [data, setData] = useState<ArtifactsResponse>({ items: [], categories: [], threads: [] });
  const [loading, setLoading] = useState(false);
  const [typeFilter, setTypeFilter] = useState<string>("all");
  const [threadFilter, setThreadFilter] = useState<string>("all");
  const [q, setQ] = useState("");
  const [scope, setScope] = useState<"current" | "all">("current");
  const [deleting, setDeleting] = useState<Set<string>>(new Set());
  const active = useConsole((s) => s.active);
  const openLightbox = useUi((s) => s.openLightbox);
  const askConfirm = useUi((s) => s.askConfirm);

  async function reload() {
    setLoading(true);
    const threadParam =
      scope === "current"
        ? active
        : threadFilter === "all"
          ? null
          : threadFilter;
    const d = await fetchArtifacts({
      type: typeFilter === "all" ? null : typeFilter,
      thread_id: threadParam,
      q: q.trim() || null,
    });
    setData(d);
    setLoading(false);
  }

  useEffect(() => {
    // 当前会话范围但尚无选中会话：直接空态，不请求全量
    if (scope === "current" && !active) {
      setData({ items: [], categories: [], threads: [] });
      setLoading(false);
      return;
    }
    let cancelled = false;
    const t = setTimeout(async () => {
      setLoading(true);
      const threadParam =
        scope === "current"
          ? active
          : threadFilter === "all"
            ? null
            : threadFilter;
      const d = await fetchArtifacts({
        type: typeFilter === "all" ? null : typeFilter,
        thread_id: threadParam,
        q: q.trim() || null,
      });
      if (!cancelled) {
        setData(d);
        setLoading(false);
      }
    }, q.trim() ? 300 : 0);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typeFilter, threadFilter, q, scope, active]);

  async function handleDelete(id: string) {
    // 沙箱 iframe 中浏览器原生 confirm 被禁，必须走自定义确认弹层（ConfirmDialog + askConfirm）
    askConfirm(
      "确认删除该产物？\n若文件位于项目目录（项目根 / web/generated / workspace）内，将同时删除磁盘原文件，操作不可恢复。",
      async () => {
        setDeleting((s) => new Set(s).add(id));
        const ok = await deleteArtifact(id);
        setDeleting((s) => {
          const n = new Set(s);
          n.delete(id);
          return n;
        });
        if (ok) {
          await reload();
        } else {
          toast("删除失败，请重试或查看服务端日志。");
        }
      },
    );
  }

  const total = data.categories.reduce((s, c) => s + c.count, 0);
  const isCurrent = scope === "current";

  return (
    <div className="art-wrap">
      <div className="art-scope">
        <button
          className={"art-scope-btn" + (isCurrent ? " on" : "")}
          onClick={() => setScope("current")}
          title="仅当前会话产出的产物"
        >
          当前会话
        </button>
        <button
          className={"art-scope-btn" + (!isCurrent ? " on" : "")}
          onClick={() => setScope("all")}
          title="跨所有会话的资产库"
        >
          资产库（全部）
        </button>
      </div>

      <div className="art-bar">
        <div className="art-chips">
          <button
            className={"art-chip" + (typeFilter === "all" ? " on" : "")}
            onClick={() => setTypeFilter("all")}
          >
            全部 <em>{total}</em>
          </button>
          {data.categories.map((c) => (
            <button
              key={c.type}
              className={"art-chip" + (typeFilter === c.type ? " on" : "")}
              onClick={() => setTypeFilter(c.type)}
            >
              {TYPE_ICON[c.type] || "📦"} {c.label} <em>{c.count}</em>
            </button>
          ))}
        </div>
        <input
          className="art-search"
          placeholder="搜索产物名 / 来源 / 路径…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
        />
        {!isCurrent && (
          <select
            className="art-thread"
            value={threadFilter}
            onChange={(e) => setThreadFilter(e.target.value)}
            title="按会话筛选"
          >
            <option value="all">全部会话</option>
            {data.threads.map((tid) => (
              <option key={tid} value={tid}>{shortId(tid)}</option>
            ))}
          </select>
        )}
      </div>

      {isCurrent && active && (
        <div className="art-scope-note">当前会话：{shortId(active)}</div>
      )}

      {loading && <div className="art-loading">加载中…</div>}

      {!loading && data.items.length === 0 ? (
        <div className="art-empty">
          {isCurrent && !active
            ? "未选择会话，无法显示当前会话产物。"
            : isCurrent
              ? "当前会话还没有登记任何产物。\n对话中触发生图、写文件、或终回复含代码块时，会自动归集到这里。"
              : "资产库还没有任何产物。\n对话中触发生图、写文件、或终回复含代码块时，会自动归集到这里。"}
        </div>
      ) : (
        <div className="art-grid">
          {data.items.map((a) => (
            <Card
              key={a.id}
              a={a}
              onImg={openLightbox}
              onDelete={handleDelete}
              deleting={deleting.has(a.id)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

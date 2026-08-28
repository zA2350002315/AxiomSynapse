import { useEffect, useMemo, useState } from "react";
import {
  clearMemories,
  deleteMemory,
  fetchMemories,
  memFeedback,
} from "../../lib/api";
import type { MemoryItem } from "../../types";
import { toast, askConfirm } from "../../store/ui";

/* 记忆类型 → 中文标签 + 图标 + 主题色（不再暴露 preference/fact 等英文术语） */
const KIND_META: Record<string, { label: string; icon: string; color: string }> = {
  preference: { label: "偏好", icon: "💖", color: "#ff5c9e" },
  fact:       { label: "事实", icon: "📌", color: "#4a9bff" },
  skill:      { label: "技能", icon: "🛠", color: "#9b6bff" },
  todo:       { label: "待办", icon: "✅", color: "#1f9d61" },
  lesson:     { label: "经验", icon: "💡", color: "#ff9f43" },
};
function kindMeta(k: string) {
  return KIND_META[k] || { label: k || "其他", icon: "📝", color: "#9b8a92" };
}

/* 来源 → 人话 */
const SRC_LABEL: Record<string, string> = {
  user: "你记的",
  agent: "AI 自动记",
  tool: "外部导入·不自动用",
};

/* score(0~10) → 重要度等级 */
function importance(score: number) {
  if (score >= 7) return { t: "高", c: "#1f9d61" };
  if (score >= 4) return { t: "中", c: "#ff9f43" };
  return { t: "低", c: "#9b8a92" };
}

const CLAMP_LEN = 90; // 内容超过此字数才需要「展开全文」

/* ================= 长期记忆 ================= */
export default function MemoriesPane() {
  const [data, setData] = useState<{ memories: MemoryItem[] } | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<number>>(new Set());

  const load = () =>
    fetchMemories().then(setData).catch(() => setData({ memories: [] }));
  useEffect(() => { void load(); }, []);

  const mems = data?.memories ?? [];

  // 各类型计数，用于顶部筛选 chip
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const m of mems) c[m.kind] = (c[m.kind] || 0) + 1;
    return c;
  }, [mems]);

  // 搜索 + 类型筛选
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return mems.filter((m) => {
      if (filter && m.kind !== filter) return false;
      if (q && !m.content.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [mems, filter, query]);

  const toggle = (id: number) =>
    setOpen((s) => {
      const n = new Set(s);
      n.has(id) ? n.delete(id) : n.add(id);
      return n;
    });

  const fb = async (id: number, d: number) => { await memFeedback(id, d); load(); };
  const del = async (id: number) => { await deleteMemory(id); load(); };
  const clear = () => askConfirm(
    "确定清空全部长期记忆吗？此操作不可恢复。",
    async () => { await clearMemories(); toast("已清空记忆"); load(); },
  );

  if (!data) return <div className="set-pane"><div className="tp-empty">加载中…</div></div>;

  return (
    <div className="set-pane">
      <div className="mem-toolbar">
        <input
          className="mem-search"
          placeholder="🔍 搜索记忆内容…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      <div className="mem-filters">
        <button
          className={"mem-fchip" + (filter === null ? " on" : "")}
          onClick={() => setFilter(null)}
        >全部 {mems.length}</button>
        {Object.keys(counts).map((k) => {
          const km = kindMeta(k);
          return (
            <button
              key={k}
              className={"mem-fchip" + (filter === k ? " on" : "")}
              onClick={() => setFilter(k)}
            >{km.icon} {km.label} {counts[k]}</button>
          );
        })}
      </div>

      <div className="set-head">
        <span>长期记忆 · 共 {filtered.length} 条</span>
        {mems.length > 0 && (
          <button className="w-edit danger" onClick={clear}>清空全部</button>
        )}
      </div>

      {filtered.length === 0 && (
        <div className="tp-empty">
          {mems.length === 0
            ? "还没有记忆。"
            : "没有匹配的记忆，换个关键词或筛选试试。"}
          <div className="tp-empty-sub">
            对话中 AI 会自动记住你的重要偏好与事实，并在需要时引用。
          </div>
        </div>
      )}

      {filtered.map((m) => {
        const km = kindMeta(m.kind);
        const imp = importance(m.score);
        const long = (m.content?.length ?? 0) > CLAMP_LEN;
        const isOpen = open.has(m.id);
        return (
          <div className="mem-card" key={m.id}>
            <div className="mem-top">
              <span
                className="mem-kind"
                style={{ color: km.color, borderColor: km.color }}
              >{km.icon} {km.label}</span>
              {m.source && m.source !== "agent" && (
                <span className="mem-src">{SRC_LABEL[m.source] || m.source}</span>
              )}
              <span className="mem-spacer" />
              <button className="w-edit" onClick={() => fb(m.id, 1)} title="这条有用">👍</button>
              <button className="w-edit" onClick={() => fb(m.id, -1)} title="这条没用">👎</button>
              <button className="w-edit danger" onClick={() => del(m.id)}>删除</button>
            </div>

            <div
              className={"mem-body" + (long && !isOpen ? " mem-clamp" : "")}
              onClick={() => long && toggle(m.id)}
            >{m.content}</div>
            {long && (
              <button className="mem-more" onClick={() => toggle(m.id)}>
                {isOpen ? "收起 ▲" : "展开全文 ▼"}
              </button>
            )}

            <div className="mem-meta">
              <span title="被 AI 检索并引用到对话里的次数">
                被引用 <b>{m.hit_count}</b> 次
              </span>
              <span className="mem-imp" title="AI 对该记忆的信任/重要程度（越高越优先引用）">
                重要度
                <i className="mem-bar">
                  <i style={{ width: `${Math.round(m.score * 10)}%`, background: imp.c }} />
                </i>
                {m.score}/10 · {imp.t}
              </span>
              {m.created && <span>最近使用 {m.created}</span>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

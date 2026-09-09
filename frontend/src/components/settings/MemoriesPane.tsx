import { useEffect, useMemo, useState } from "react";
import {
  clearMemories,
  deleteMemory,
  fetchMemories,
  memFeedback,
} from "../../lib/api";
import type { MemoryItem } from "../../types";
import { toast, askConfirm } from "../../store/ui";
import { Segmented, Skeleton, EmptyGuide, ErrorState } from "../ui";
import MemoryGraph from "./MemoryGraph";

/* ===== 后端操作 ===== */
const retractMemory = (id: number) =>
  fetch("/api/memory/retract", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
const reinstateMemory = (id: number) =>
  fetch("/api/memory/reinstate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
const rebuildLinks = () =>
  fetch("/api/memory/rebuild-links", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
const synthesize = () =>
  fetch("/api/memory/synthesize", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });

/* ===== 元数据映射 ===== */
const KIND_META: Record<string, { label: string; icon: string; color: string }> = {
  preference: { label: "偏好", icon: "💖", color: "#ff5c9e" },
  fact:       { label: "事实", icon: "📌", color: "#4a9bff" },
  skill:      { label: "技能", icon: "🛠", color: "#9b6bff" },
  todo:       { label: "待办", icon: "✅", color: "#1f9d61" },
  lesson:     { label: "经验", icon: "💡", color: "#ff9f43" },
};
const kindMeta = (k: string) => KIND_META[k] || { label: k || "其他", icon: "📝", color: "#9b8a92" };

const STATUS_LABEL: Record<string, string> = {
  active: "生效中", pending: "待确认", conflict: "冲突", retracted: "已撤回",
};

const CLAMP_LEN = 100;

/* ================= 记忆面板（按 view 拆分） ================= */
export default function MemoriesPane({ view = "memories" }: { view?: "memories" | "brief" | "advanced" | "graph" }) {
  if (view === "brief") return <MemoryBrief />;
  if (view === "advanced") return <MemoryAdvanced />;
  if (view === "graph") return <MemoryGraph />;
  return <MemoryList />;
}

/* ================= 长期记忆列表 ================= */
function MemoryList() {
  const [data, setData] = useState<{ memories: MemoryItem[]; link_count?: number } | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [kindFilter, setKindFilter] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<"active" | "pending" | "retracted">("active");
  const [open, setOpen] = useState<Set<number>>(new Set());

  const load = () => {
    setError(null);
    return fetchMemories().then(setData).catch((e) => setError((e as Error)?.message || "加载失败"));
  };
  useEffect(() => { void load(); }, []);

  const mems = data?.memories ?? [];

  const kindCounts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const m of mems) {
      if ((m.status || "active") !== "active") continue;
      c[m.kind] = (c[m.kind] || 0) + 1;
    }
    return c;
  }, [mems]);

  const statusCounts = useMemo(() => {
    const c: Record<string, number> = { active: 0, pending: 0, retracted: 0 };
    for (const m of mems) c[m.status || "active"] = (c[m.status || "active"] || 0) + 1;
    return c;
  }, [mems]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return mems.filter((m) => {
      if ((m.status || "active") !== statusFilter) return false;
      if (kindFilter && m.kind !== kindFilter) return false;
      if (q && !m.content.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [mems, query, kindFilter, statusFilter]);

  const toggle = (id: number) => setOpen((s) => {
    const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n;
  });

  const fb = async (id: number, d: number) => {
    try { await memFeedback(id, d); toast(d > 0 ? "已标记有用" : "已标记无用"); load(); }
    catch { toast("反馈失败"); }
  };

  const doRetract = (id: number) => askConfirm("撤回这条记忆？不再注入模型，可恢复。", async () => {
    await retractMemory(id); toast("已撤回"); load();
  });

  const doReinstate = (id: number) => { reinstateMemory(id).then(() => { toast("已恢复"); load(); }); };

  const del = (id: number) => askConfirm("删除这条记忆？不可恢复。", async () => {
    await deleteMemory(id); load();
  });

  const clear = () => askConfirm("清空全部记忆？不可恢复。", async () => {
    await clearMemories(); toast("已清空"); load();
  });

  if (!data && !error) return <div className="set-pane"><Skeleton variant="list" rows={4} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => void load()} /></div>;
  if (!data) return null;

  return (
    <div className="set-pane">
      {/* 搜索 + 状态筛选 */}
      <div className="mem-toolbar-row">
        <input className="mem-search" placeholder="🔍 搜索记忆…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <Segmented
          value={statusFilter}
          options={[
            { id: "active", label: `生效 ${statusCounts.active || 0}` },
            { id: "pending", label: `待确认 ${statusCounts.pending || 0}` },
            { id: "retracted", label: `已撤回 ${statusCounts.retracted || 0}` },
          ]}
          onChange={(v) => setStatusFilter(v)}
        />
      </div>

      {/* 类型筛选（仅 active） */}
      {statusFilter === "active" && Object.keys(kindCounts).length > 0 && (
        <div className="mem-kind-row">
          <button className={"mem-kind-chip" + (kindFilter === null ? " on" : "")} onClick={() => setKindFilter(null)}>全部</button>
          {Object.keys(kindCounts).map((k) => {
            const km = kindMeta(k);
            return (
              <button key={k} className={"mem-kind-chip" + (kindFilter === k ? " on" : "")} onClick={() => setKindFilter(k)}
                style={kindFilter === k ? { borderColor: km.color, color: km.color } : undefined}>
                {km.icon} {km.label}
              </button>
            );
          })}
        </div>
      )}

      {/* 列表头 */}
      <div className="mem-list-head">
        <span>{filtered.length} 条记忆{data.link_count ? ` · ${data.link_count} 关联` : ""}</span>
        {mems.length > 0 && <button className="mem-link-danger" onClick={clear}>清空</button>}
      </div>

      {/* 空状态 */}
      {filtered.length === 0 && (
        mems.length === 0 ? (
          <EmptyGuide icon="🧠" title="还没有长期记忆"
            description="AI 会在对话中自动记住你的偏好、事实和经验，跨会话保留。"
            examples={["偏好：回复用表格", "事实：开发 axiom-synapse", "经验：踩过的坑"]} />
        ) : <div className="tp-empty">没有匹配的记忆</div>
      )}

      {/* 记忆列表 */}
      {filtered.map((m) => {
        const km = kindMeta(m.kind);
        const long = (m.content?.length ?? 0) > CLAMP_LEN;
        const isOpen = open.has(m.id);
        const isRetracted = m.status === "retracted";
        const isPending = m.status === "pending";
        return (
          <div className={"grp-card mem-card-item" + (isRetracted ? " mem-card-retracted" : "")} key={m.id}>
            <div className="g-head" onClick={() => long && toggle(m.id)} style={{ cursor: long ? "pointer" : "default" }}>
              <span className="g-ic" style={{ color: km.color, background: km.color + "18" }}>{km.icon}</span>
              <div className="g-info">
                <div className="g-name">
                  {km.label}
                  <span className="g-desc">
                    {m.source && m.source !== "agent" && `· ${m.source === "user" ? "你记的" : m.source}`}
                    {m.status && m.status !== "active" && ` · ${STATUS_LABEL[m.status] || m.status}`}
                    {m.created && ` · ${m.created}`}
                  </span>
                </div>
                <div className={"g-desc mem-card-content" + (long && !isOpen ? " mem-card-clamp" : "")}>{m.content}</div>
              </div>
              <div className="mem-card-actions" onClick={(e) => e.stopPropagation()}>
                <button className="w-edit mem-card-btn" onClick={() => fb(m.id, 1)} title="有用">👍</button>
                <button className="w-edit mem-card-btn" onClick={() => fb(m.id, -1)} title="无用">👎</button>
                {isRetracted ? (
                  <button className="w-edit mem-card-btn mem-card-primary" onClick={() => doReinstate(m.id)}>恢复</button>
                ) : isPending ? (
                  <button className="w-edit mem-card-btn mem-card-primary" onClick={() => doReinstate(m.id)}>确认</button>
                ) : (
                  <button className="w-edit mem-card-btn" onClick={() => doRetract(m.id)}>撤回</button>
                )}
                <button className="w-edit danger mem-card-btn" onClick={() => del(m.id)}>删除</button>
              </div>
            </div>
          </div>
        );
      })}
    </div>
  );
}

/* ================= 记忆摘要 ================= */
function MemoryBrief() {
  const [briefDoc, setBriefDoc] = useState("");
  const [briefMeta, setBriefMeta] = useState("");
  const [briefCopied, setBriefCopied] = useState(false);
  const [regenBusy, setRegenBusy] = useState(false);
  const [loading, setLoading] = useState(true);

  const loadBrief = () => {
    setLoading(true);
    fetch("/api/memory/brief").then((r) => r.json()).then((raw) => {
      const d = raw.ok ? raw.data : raw;
      setBriefDoc(d?.content || "");
      setBriefMeta(d?.updated_at || "");
    }).finally(() => setLoading(false));
  };
  useEffect(loadBrief, []);

  const copyBrief = async () => {
    try { await navigator.clipboard.writeText(briefDoc); setBriefCopied(true); setTimeout(() => setBriefCopied(false), 2000); } catch { /* 忽略 */ }
  };
  const doSaveBrief = async () => {
    await fetch("/api/memory/brief", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ content: briefDoc }) });
    toast("摘要已保存"); loadBrief();
  };
  const doRegenBrief = async () => {
    setRegenBusy(true); const before = briefMeta;
    await fetch("/api/memory/brief/regen", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    let tries = 0;
    const t = setInterval(() => {
      tries += 1;
      fetch("/api/memory/brief").then((r) => r.json()).then((raw) => {
        const d = raw.ok ? raw.data : raw;
        const has = !!(d?.content && d.content.trim());
        const changed = has && (d.updated_at !== before || d.content !== briefDoc);
        if (changed || tries > 10) {
          clearInterval(t); setBriefDoc(d.content); setBriefMeta(d.updated_at); setRegenBusy(false);
          toast(has ? "摘要已更新" : "蒸馏未产生内容");
        }
      });
    }, 1500);
  };

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={3} /></div>;

  return (
    <div className="set-pane">
      <div className="grp-card mem-card-item">
        <div style={{ padding: "4px 0 10px" }}>
          <div className="g-name" style={{ marginBottom: 4 }}>📋 记忆摘要</div>
          <div className="g-desc">{briefMeta ? `蒸馏于 ${briefMeta} · 注入模型优先使用这份` : "尚未生成——AI 蒸馏或手写后生效"}</div>
        </div>
        <textarea className="inp" value={briefDoc}
          placeholder="主题化的长期记忆档案，例如：&#10;## 项目与环境&#10;在 D:/AI/Agent 开发 axiom-synapse…&#10;## 偏好&#10;回复用表格，称呼 AN。"
          onChange={(e) => setBriefDoc(e.target.value)} rows={12} style={{ resize: "vertical", fontFamily: "ui-monospace, Consolas, monospace", fontSize: 12.5, lineHeight: 1.7 }} />
        <div style={{ marginTop: 12, display: "flex", gap: 8, alignItems: "center" }}>
          <button className="w-primary" onClick={() => void doRegenBrief()} disabled={regenBusy}>
            {regenBusy ? "⏳ 蒸馏中…" : "✨ AI 蒸馏"}
          </button>
          <button className="w-edit" onClick={() => void doSaveBrief()}>💾 保存</button>
          <button className="w-edit" onClick={() => void copyBrief()}>{briefCopied ? "✓ 已复制" : "📋 复制"}</button>
        </div>
        <div className="set-hint" style={{ marginTop: 10 }}>这份摘要是注入模型的长期记忆正文；编辑后立即生效，AI 蒸馏会用你的记忆列表重建它。</div>
      </div>
    </div>
  );
}

/* ================= 高级操作 ================= */
function MemoryAdvanced() {
  const [busy, setBusy] = useState<string | null>(null);

  const doRebuildLinks = async () => {
    setBusy("links"); try { await rebuildLinks(); toast("关联图已重建"); } catch { toast("重建失败"); } setBusy(null);
  };
  const doSynthesize = async () => {
    setBusy("synth"); try { await synthesize(); toast("画像已合成"); } catch { toast("合成失败"); } setBusy(null);
  };

  return (
    <div className="set-pane">
      <div className="grp-card mem-card-item">
        <div className="g-name" style={{ marginBottom: 4 }}>🔗 重建关联图</div>
        <div className="g-desc" style={{ marginBottom: 12 }}>手动全量重建记忆间的共现语义关联。AI 会自动维护，一般无需手动触发。</div>
        <button className="w-edit" onClick={() => void doRebuildLinks()} disabled={busy === "links"}>
          {busy === "links" ? "⏳ 重建中…" : "开始重建"}
        </button>
      </div>

      <div className="grp-card mem-card-item">
        <div className="g-name" style={{ marginBottom: 4 }}>👤 重新合成画像</div>
        <div className="g-desc" style={{ marginBottom: 12 }}>从原子记忆重新派生用户画像缓存。画像是记忆的纯函数派生，随时可重建。</div>
        <button className="w-edit" onClick={() => void doSynthesize()} disabled={busy === "synth"}>
          {busy === "synth" ? "⏳ 合成中…" : "开始合成"}
        </button>
      </div>
    </div>
  );
}

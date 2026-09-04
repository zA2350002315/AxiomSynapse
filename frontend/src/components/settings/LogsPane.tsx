import { useEffect, useMemo, useRef, useState } from "react";
import { fetchLogs, type LogEntry } from "../../lib/api";

/* ================= 运行日志 =================
   实时：SSE /api/logs/stream 推送（秒级）+ 断线自动回退轮询兜底。
   详细：引擎关键事件（[llm] token/耗时 / [tool] 成败耗时 / [planner] 决策 /
   [skill] 加载 / [memory] 注入 / [rules] 注入 / [credit] 归因）全部带标签入环，
   支持级别过滤 + 关键词搜索。 */

const MAX_SHOWN = 2000;

type QuickFilter = "all" | "issues" | "slow" | "tool" | "llm";

/* 结构化字段（后端 _parse_log_fields 解析引擎 print 文本而来）。
   主流可观测性（LangSmith/Langfuse）的做法：日志=带元数据的事件，可按
   tag/thread/step/耗时/token 任意维度过滤聚合，而不是纯文本流。 */
type LogFields = {
  tag?: string; cat?: CatFilter; thread?: string; step?: number;
  dur_ms?: number; ok?: boolean; tool?: string;
  in_tokens?: number; out_tokens?: number; cache_hit?: number; cache_rate?: number;
  tools_len?: number; hist_len?: number;
};

type CatFilter = "llm" | "tool" | "memory" | "guard" | "system";

const CAT_META: Record<string, { label: string; icon: string }> = {
  llm: { label: "LLM", icon: "🧠" },
  tool: { label: "工具", icon: "🔧" },
  memory: { label: "记忆", icon: "📚" },
  guard: { label: "护栏", icon: "🛡" },
  system: { label: "系统", icon: "⚙" },
};

/* 任务导向快捷筛选（产品化：不暴露"级别/分类"两个专业维度，合并成语义动作） */
const QUICKS: { id: QuickFilter; label: string; title: string }[] = [
  { id: "all", label: "全部", title: "显示全部日志" },
  { id: "issues", label: "⚠ 问题", title: "只看错误与警告" },
  { id: "slow", label: "⏱ 慢", title: "只看耗时 >3s 的事件（定位瓶颈）" },
  { id: "tool", label: "🔧 工具", title: "只看工具执行" },
  { id: "llm", label: "🧠 LLM", title: "只看模型调用" },
];

/** 耗时徽标：>3s 黄、>10s 红（瓶颈一眼可见） */
function durBadge(ms?: number) {
  if (ms === undefined) return null;
  const cls = ms > 10000 ? "slow-bad" : ms > 3000 ? "slow-warn" : "";
  return <span className={"log-badge " + cls}>{ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`}</span>;
}

const LEVEL_ICON: Record<string, string> = {
  error: "✕",
  warn: "!",
  ok: "✓",
  info: "·",
};

export default function LogsPane() {
  const [lines, setLines] = useState<LogEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [paused, setPaused] = useState(false);
  const [stuck, setStuck] = useState(true);
  const [live, setLive] = useState(true);
  const [quick, setQuick] = useState<QuickFilter>("all");
  const [menuOpen, setMenuOpen] = useState(false);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [keyword, setKeyword] = useState("");
  const boxRef = useRef<HTMLDivElement>(null);
  const seqRef = useRef(0);
  const maxSeq = useRef(0); // 已见最大 seq（SSE 重连快照去重）
  const totalRef = useRef(0); // 轮询游标（SSE 连接不因 total 变化而重建）

  /* ---------- SSE 实时流 + 轮询兜底 ---------- */
  useEffect(() => {
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setInterval> | null = null;
    let cancelled = false;

    const append = (entries: LogEntry[], newTotal: number) => {
      if (cancelled) return;
      setLines((prev) => {
        const seen = new Set(prev.map((l) => l.seq).filter((s) => s !== undefined));
        const fresh = entries.filter((e) => e.seq === undefined || !seen.has(e.seq));
        return [...prev, ...fresh].slice(-MAX_SHOWN);
      });
      totalRef.current = newTotal;
      setTotal(newTotal);
    };

    const poll = async () => {
      if (paused || cancelled) return;
      try {
        const d = await fetchLogs(totalRef.current);
        if (cancelled) return;
        setLive(true);
        if (d.total < totalRef.current) {
          const d2 = await fetchLogs();
          if (cancelled) return;
          setLines(d2.entries);
          totalRef.current = d2.total;
          setTotal(d2.total);
          maxSeq.current = Math.max(maxSeq.current, ...(d2.entries.map((e) => e.seq ?? 0)));
        } else if (d.entries.length > 0) {
          append(d.entries, d.total);
        } else {
          totalRef.current = d.total;
          setTotal(d.total);
        }
      } catch {
        if (!cancelled) setLive(false);
      }
    };

    const stopPoll = () => { if (timer) { clearInterval(timer); timer = null; } };

    const startPoll = () => {
      if (!timer) {
        timer = setInterval(() => { void poll(); }, 2500);
      }
    };

    /* SSE 主通道 */
    es = new EventSource("/api/logs/stream");
    es.onmessage = (ev) => {
      if (cancelled) return;
      try {
        const d = JSON.parse(ev.data) as LogEntry;
        if (paused) return;
        if (d.seq !== undefined && d.seq <= maxSeq.current) return; // 重连快照去重
        if (d.seq !== undefined) maxSeq.current = d.seq;
        setLive(true);
        setLines((prev) => {
          if (d.seq !== undefined && prev.some((l) => l.seq === d.seq)) return prev;
          return [...prev, d].slice(-MAX_SHOWN);
        });
      } catch { /* 忽略坏帧 */ }
    };
    es.onopen = () => { if (!cancelled) { setLive(true); stopPoll(); } };
    es.onerror = () => { if (!cancelled) { setLive(false); startPoll(); } };

    return () => {
      cancelled = true;
      es?.close();
      stopPoll();
    };
  }, [paused]);

  /* ---------- 跟随滚动 ---------- */
  useEffect(() => {
    const el = boxRef.current;
    if (el && stuck && !paused) el.scrollTop = el.scrollHeight;
  }, [lines, stuck, paused]);

  const closeMenu = () => { if (menuOpen) setMenuOpen(false); };
  const onScroll = () => {
    const el = boxRef.current;
    if (!el) return;
    setStuck(el.scrollHeight - el.scrollTop - el.clientHeight < 60);
  };

  const clear = () => {
    setLines([]);
    totalRef.current = 0;
    setTotal(0);
    maxSeq.current = 0;
    seqRef.current++;
  };

  const [draftMsg, setDraftMsg] = useState("");
  const [showDrafts, setShowDrafts] = useState(false);
  const [drafts, setDrafts] = useState<{ id: string; created_at?: string; query?: string; log_text?: string; trigger?: Record<string, unknown> }[]>([]);

  const loadDrafts = async () => {
    try {
      const r = await fetch("/api/golden/drafts");
      const d = await r.json();
      setDrafts(d?.cases || []);
      return d?.cases || [];
    } catch { return []; }
  };

  const toggleDrafts = async () => {
    const next = !showDrafts;
    setShowDrafts(next);
    if (next) void loadDrafts();
  };

  const draftAction = async (id: string, action: "promote" | "delete") => {
    try {
      const r = await fetch("/api/golden/draft-action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id, action }),
      });
      const d = await r.json();
      if (d?.ok) {
        setDrafts((prev) => prev.filter((x) => x.id !== id));
        setDraftMsg(action === "promote" ? `✓ 已迁入正式评测集（${d.promoted?.id}）` : "✓ 草稿已删除");
      } else {
        setDraftMsg(`✕ ${d?.error || "操作失败"}`);
      }
    } catch { setDraftMsg("✕ 操作失败"); }
    setTimeout(() => setDraftMsg(""), 4000);
  };

  /** 一键起草评测用例：真实失败/慢事件 → eval/golden_drafts.json（人工确认后入正式集） */
  const draftCase = async (l: LogEntry) => {
    const f = (l as LogEntry & { f?: LogFields }).f || {};
    setDraftMsg("…起草中");
    try {
      const r = await fetch("/api/golden/draft", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ thread_id: f.thread || "", text: l.text, fields: f }),
      });
      const d = await r.json();
      setDraftMsg(d?.ok ? `✓ 已起草 ${d.draft?.id}（待人工确认入正式集）` : "✕ 起草失败");
    } catch {
      setDraftMsg("✕ 起草失败");
    }
    setTimeout(() => setDraftMsg(""), 4000);
  };

  const copy = async () => {
    const text = filtered
      .map((l) => `${new Date(l.ts * 1000).toLocaleTimeString("zh-CN", { hour12: false })} ${l.text}`)
      .join("\n");
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      boxRef.current?.focus();
    }
  };

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return lines.filter((l) => {
      const f = (l as LogEntry & { f?: LogFields }).f;
      const lv = l.level || "info";
      if (quick === "issues" && lv !== "error" && lv !== "warn") return false;
      if (quick === "slow" && !(f?.dur_ms !== undefined && f.dur_ms > 3000)) return false;
      if (quick === "tool" && (f?.cat || "system") !== "tool") return false;
      if (quick === "llm" && (f?.cat || "system") !== "llm") return false;
      if (kw && !l.text.toLowerCase().includes(kw)) return false;
      return true;
    });
  }, [lines, quick, keyword]);

  /* 汇总条：本屏日志的关键指标（主流 trace UI 顶部必带） */
  const stats = useMemo(() => {
    let llmCalls = 0, toolOk = 0, toolFail = 0, tokens = 0, slowest = 0;
    for (const l of filtered) {
      const f = (l as LogEntry & { f?: LogFields }).f;
      if (!f) continue;
      if (f.cat === "llm" && f.dur_ms !== undefined && f.step !== undefined) llmCalls++;
      if (f.cat === "tool") { if (f.ok === false) toolFail++; else if (f.ok === true) toolOk++; }
      if (f.in_tokens) tokens += f.in_tokens;
      if (f.out_tokens) tokens += f.out_tokens;
      if (f.dur_ms && f.dur_ms > slowest) slowest = f.dur_ms;
    }
    return { llmCalls, toolOk, toolFail, tokens, slowest };
  }, [filtered]);

  
/** 产品化文案：默认显示人话摘要（原始引擎文本在展开详情里）。
    Codex/Hermes 原则：界面说人话，内部术语不外露。 */
function friendlyText(l: LogEntry): string | null {
  const f = (l as LogEntry & { f?: LogFields }).f;
  if (!f || !f.tag) return null;
  const fmt = (n?: number) => (n ?? 0).toLocaleString();
  const strip = (t: string) => t.replace(/^\[[a-z_]+(?::[^\]]+)?\]\s*/i, "");
  switch (f.tag) {
    case "llm":
      return `模型调用 · ${fmt(f.in_tokens)}→${fmt(f.out_tokens)} tok`
        + (f.cache_rate !== undefined ? ` · 命中 ${(f.cache_rate * 100).toFixed(0)}%` : "");
    case "tool":
      return `工具 ${f.tool || ""} · ${f.ok === false ? "失败" : "完成"}`;
    case "preq":
      return `上下文组装 · schema ${(f.tools_len || 0).toLocaleString()} 字符 · 历史 ${(f.hist_len || 0).toLocaleString()}`;
    case "transcript":
      return "会话原文已存档";
    case "memory":
    case "plan":
    case "yield":
    case "budget":
    case "lite":
      return strip(l.text);
    default:
      return null;  // system 类（mcp/scheduler 等）保持原文
  }
}

const levelClass = (l: LogEntry) => (l.level || "info") === "error" ? "err" : (l.level || "info") === "warn" ? "warn" : (l.level || "info") === "ok" ? "ok" : "";

  return (
    <div className="set-pane logs-pane">
      <div className="logs-toolbar">
        <span className={"logs-dot " + (live ? "on" : "off")} title={live ? "实时连接" : "轮询兜底"}>
          {live ? "●" : "○"}
        </span>
        <input
          className="lv-search"
          placeholder="搜索日志…"
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
        />
        <span className="logs-count" title={`缓冲 ${total} 条`}>{filtered.length} 行</span>
        <div className="logs-more-wrap">
          <button
            className={"w-edit logs-more" + (menuOpen ? " active" : "")}
            onClick={() => { setMenuOpen(!menuOpen); if (!menuOpen) void loadDrafts(); }}
            title="更多操作"
          >
            ⋯
          </button>
          {menuOpen && (
            <div className="logs-menu">
              <button onClick={() => { setPaused(!paused); setMenuOpen(false); }}>
                {paused ? "▶ 继续滚动" : "⏸ 暂停滚动"}
              </button>
              <button onClick={() => { setStuck(true); setMenuOpen(false); }}>⬇ 跟随底部</button>
              <button onClick={() => { void copy(); setMenuOpen(false); }}>📋 复制日志</button>
              <button onClick={() => { clear(); setMenuOpen(false); }}>🧹 清屏</button>
              <div className="logs-menu-sep" />
              <button onClick={() => { void toggleDrafts(); }}>
                📥 用例草稿{drafts.length > 0 ? `（${drafts.length}）` : ""}
              </button>
            </div>
          )}
        </div>
      </div>

      <div className="logs-filters">
        {QUICKS.map((q) => (
          <button
            key={q.id}
            className={"lv-chip" + (quick === q.id ? " active" : "")}
            title={q.title}
            onClick={() => setQuick(q.id)}
          >
            {q.label}
          </button>
        ))}
        <span className="logs-stats">
          LLM {stats.llmCalls} · 工具 ✓{stats.toolOk}
          {stats.toolFail > 0 && <b className="err"> ✕{stats.toolFail}</b>} ·
          {" "}{stats.tokens.toLocaleString()} tok
        </span>
      </div>

      {draftMsg && <div className="logs-draft-msg">{draftMsg}</div>}

      {showDrafts && (
        <div className="drafts-panel">
          <div className="drafts-head">
            评测用例草稿（真实运行事件起草；确认有价值 → 迁入正式集参与跑批）
          </div>
          {drafts.length === 0 && <div className="drafts-empty">暂无草稿——点击日志行展开详情，点「存为评测用例」即可起草</div>}
          {drafts.map((d) => (
            <div key={d.id} className="draft-item">
              <div className="draft-meta">
                <b>{d.id}</b>
                <span>{d.created_at}</span>
                {d.trigger && (
                  <span className="draft-trig">
                    {String((d.trigger as { tag?: string }).tag || "")}
                    {(d.trigger as { dur_ms?: number }).dur_ms !== undefined &&
                      ` · ${(((d.trigger as { dur_ms?: number }).dur_ms) || 0) / 1000}s`}
                    {(d.trigger as { tool?: string }).tool &&
                      ` · ${String((d.trigger as { tool?: string }).tool)}`}
                  </span>
                )}
              </div>
              <div className="draft-q">{d.query || d.log_text}</div>
              <div className="draft-ops">
                <button className="w-edit" onClick={() => void draftAction(d.id, "promote")}>✓ 迁入正式集</button>
                <button className="w-edit" onClick={() => void draftAction(d.id, "delete")}>✕ 丢弃</button>
              </div>
            </div>
          ))}
        </div>
      )}

      <div ref={boxRef} className="logs-box" onScroll={onScroll} onClick={closeMenu} tabIndex={0}>
        {filtered.length === 0 && (
          <div className="tp-empty">
            {lines.length === 0
              ? "暂无日志（引擎事件会实时出现在这里：LLM 调用 / 工具执行 / 规划决策…）"
              : "没有符合过滤条件的日志"}
          </div>
        )}
        {filtered.map((l, i) => {
          const f = (l as LogEntry & { f?: LogFields }).f;
          const key = l.seq ?? i;
          const open = expanded === key;
          return (
            <div key={key}>
              <div
                className={"log-line " + levelClass(l) + (f ? " clickable" : "")}
                onClick={() => f && setExpanded(open ? null : key)}
              >
                <span className="log-lv">{LEVEL_ICON[l.level || "info"]}</span>
                <span className="log-ts">
                  {new Date(l.ts * 1000).toLocaleTimeString("zh-CN", { hour12: false })}
                </span>
                {f?.cat && (
                  <span className="log-cat" title={`标签 ${f.tag || ""}`}>
                    {CAT_META[f.cat]?.icon || "⚙"}
                  </span>
                )}
                {f?.step !== undefined && <span className="log-step">#{f.step}</span>}
                <span className="log-text" title={l.text}>{friendlyText(l) ?? l.text}</span>
                {f?.in_tokens !== undefined && (
                  <span className="log-badge tok">
                    {f.in_tokens.toLocaleString()}→{f.out_tokens ?? 0}
                  </span>
                )}
                {durBadge(f?.dur_ms)}
              </div>
              {open && f && (
                <div className="log-detail">
                  <div className="log-detail-row">
                    <b>标签</b> {f.tag} <b>分类</b> {f.cat}
                    {f.thread && <><b>线程</b> {f.thread}</>}
                    {f.tool && <><b>工具</b> {f.tool}</>}
                    {f.ok !== undefined && <><b>状态</b> {f.ok ? "成功" : "失败"}</>}
                  </div>
                  {f.cache_rate !== undefined && (
                    <div className="log-detail-row">
                      <b>缓存命中</b> {(f.cache_rate * 100).toFixed(1)}%（{f.cache_hit ?? 0} tok）
                      {f.tools_len !== undefined && <><b>工具 schema</b> {f.tools_len.toLocaleString()} 字符</>}
                      {f.hist_len !== undefined && <><b>历史</b> {f.hist_len.toLocaleString()} 字符</>}
                    </div>
                  )}
                  <div className="log-detail-raw">{l.text}</div>
                  <button className="log-case-btn in-detail" onClick={() => void draftCase(l)}>
                    📋 存为评测用例
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

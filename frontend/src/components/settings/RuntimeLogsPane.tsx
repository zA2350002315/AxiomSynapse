import { useEffect, useMemo, useRef, useState, useCallback } from "react";
import { ws } from "../../lib/ws";
import {
  ScrollText, Pause, Play, Trash2, Download,
  CheckCircle, XCircle, AlertTriangle, Info, RefreshCw, Terminal,
  Activity, Cpu, Zap, Clock, Wrench, ChevronDown, ChevronRight, Filter,
  Shield, Search, AlertCircle,
} from "../../lib/icons";

/* ================= 运行健康面板（双 Tab） =================
   Tab1 概览：/api/health 聚合统计
   Tab2 原始日志：GET /api/logs + WS 实时流（级别/分类/线程过滤 + 搜索 + 展开详情 + 暂停/导出） */

type LogEntry = {
  ts: number;
  text: string;
  level: "info" | "ok" | "warn" | "error";
  seq: number;
  f?: Record<string, unknown>;
};

type HealthData = {
  status: string;
  uptime_sec: number | null;
  current_model: string;
  log_counts: { error: number; warn: number; ok: number; info: number; total: number };
  recent_errors: { ts: number; text: string; level: string }[];
  slow_requests: { ts: number; path: string; ms: number }[];
  tool_stats: { calls: number; failures: number; failure_rate: number; avg_dur_ms: number };
  llm_stats: { calls: number; total_tokens: number; cache_hit_rate: number };
};

type LevelFilter = "all" | "info" | "ok" | "warn" | "error";
type CatFilter = "all" | "llm" | "tool" | "memory" | "system" | "guard";

const LEVEL_META: Record<string, { label: string; icon: React.ReactNode; color: string; bg: string }> = {
  ok:    { label: "OK",    icon: <CheckCircle size={10} />,    color: "#68d391", bg: "rgba(104,211,145,.1)" },
  error: { label: "ERR",   icon: <XCircle size={10} />,       color: "#fc8181", bg: "rgba(252,129,129,.1)" },
  warn:  { label: "WARN",  icon: <AlertTriangle size={10} />, color: "#f6e05e", bg: "rgba(246,224,94,.1)" },
  info:  { label: "INFO",  icon: <Info size={10} />,          color: "#90cdf4", bg: "rgba(144,205,244,.1)" },
};

const CAT_META: Record<string, { label: string; color: string }> = {
  llm:    { label: "LLM",    color: "#b794f4" },
  tool:   { label: "TOOL",   color: "#f687b3" },
  memory: { label: "MEM",    color: "#4fd1c5" },
  system: { label: "SYS",    color: "#a0aec0" },
  guard:  { label: "GUARD",  color: "#f6ad55" },
};

const LEVEL_FILTERS: { id: LevelFilter; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "info", label: "INFO" },
  { id: "ok", label: "OK" },
  { id: "warn", label: "WARN" },
  { id: "error", label: "ERR" },
];

const CAT_FILTERS: { id: CatFilter; label: string }[] = [
  { id: "all", label: "全部分类" },
  { id: "llm", label: "LLM" },
  { id: "tool", label: "工具" },
  { id: "memory", label: "记忆" },
  { id: "system", label: "系统" },
  { id: "guard", label: "守护" },
];

function fmtTime(ts: number): string {
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" }) +
    "." + String(d.getMilliseconds()).padStart(3, "0");
}

function fmtUptime(sec: number | null): string {
  if (!sec) return "-";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

const badgeStyle = (color: string): React.CSSProperties => ({
  display: "inline-flex", alignItems: "center", gap: 3,
  padding: "1px 6px", borderRadius: 4, fontSize: 10, fontWeight: 600,
  background: "rgba(255,255,255,.06)", color, border: `1px solid ${color}33`,
  cursor: "default", whiteSpace: "nowrap",
});

/** 全部结构化字段 badge */
function FieldBadges({ f, onThreadClick }: { f?: Record<string, unknown>; onThreadClick?: (t: string) => void }) {
  if (!f) return null;
  const badges: React.ReactNode[] = [];
  if (f.tag) {
    const cat = String(f.cat || "");
    const cm = CAT_META[cat];
    badges.push(
      <span key="tag" style={{ ...badgeStyle(cm?.color || "#a0aec0"), fontFamily: "monospace" }}>
        [{String(f.tag)}]
      </span>
    );
  }
  if (f.thread) {
    badges.push(
      <span
        key="thread"
        style={{ ...badgeStyle("#63b3ed"), cursor: "pointer", fontFamily: "monospace" }}
        onClick={(e) => { e.stopPropagation(); onThreadClick?.(String(f!.thread)); }}
        title="点击只看该线程"
      >
        #{String(f.thread).slice(-8)}
      </span>
    );
  }
  if (typeof f.step === "number") badges.push(<span key="step" style={badgeStyle("#d6bcfa")}>step={f.step}</span>);
  if (typeof f.dur_ms === "number") {
    const v = f.dur_ms;
    badges.push(<span key="dur" style={badgeStyle(v > 2000 ? "#fc8181" : v > 500 ? "#f6e05e" : "#68d391")}>{v < 1000 ? `${v}ms` : `${(v/1000).toFixed(1)}s`}</span>);
  }
  if (typeof f.in_tokens === "number") badges.push(<span key="in" style={badgeStyle("#90cdf4")}>in={f.in_tokens}</span>);
  if (typeof f.out_tokens === "number") badges.push(<span key="out" style={badgeStyle("#68d391")}>out={f.out_tokens}</span>);
  if (typeof f.cache_rate === "number") badges.push(<span key="rate" style={badgeStyle(f.cache_rate > 0.5 ? "#f6e05e" : "#a0aec0")}>命中{Math.round(f.cache_rate * 100)}%</span>);
  if (typeof f.cache_hit === "number") badges.push(<span key="hit" style={badgeStyle("#f6e05e")}>命中{f.cache_hit}</span>);
  if (typeof f.tools_len === "number") badges.push(<span key="tools" style={badgeStyle("#f687b3")}>tools={f.tools_len}</span>);
  if (typeof f.hist_len === "number") badges.push(<span key="hist" style={badgeStyle("#4fd1c5")}>hist={f.hist_len}</span>);
  if (f.tool) badges.push(<span key="tool" style={{ ...badgeStyle("#f687b3"), maxWidth: 120, overflow: "hidden", textOverflow: "ellipsis" }}>{String(f.tool)}</span>);
  if (f.ok === true) badges.push(<span key="ok" style={badgeStyle("#68d391")}>✓</span>);
  if (f.ok === false) badges.push(<span key="fail" style={badgeStyle("#fc8181")}>✗</span>);
  return <span style={{ display: "inline-flex", gap: 4, marginLeft: 8, flexWrap: "wrap" }}>{badges}</span>;
}

/* ---------- 概览 Tab ---------- */
function HealthOverview({ data, onRefresh }: { data: HealthData | null; onRefresh: () => void }) {
  if (!data) return <div style={{ padding: 24, textAlign: "center", color: "var(--txt-dim)" }}>加载中…</div>;
  const lc = data.log_counts;
  const ts = data.tool_stats;
  const ls = data.llm_stats;

  return (
    <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 14 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "4px 10px", borderRadius: 6, background: "rgba(104,211,145,.12)", color: "#68d391", fontSize: 13, fontWeight: 700 }}>
          <span style={{ width: 8, height: 8, borderRadius: "50%", background: "#68d391", animation: "pulse 2s infinite" }} />
          运行中
        </span>
        <span style={{ fontSize: 12, color: "var(--txt-dim)" }}><Clock size={11} style={{ verticalAlign: -1, marginRight: 3 }} />运行 {fmtUptime(data.uptime_sec)}</span>
        <span style={{ fontSize: 12, color: "var(--txt-dim)" }}><Zap size={11} style={{ verticalAlign: -1, marginRight: 3 }} />{data.current_model}</span>
        <button onClick={onRefresh} style={{ marginLeft: "auto", ...badgeStyle("#90cdf4"), cursor: "pointer", border: "1px solid rgba(144,205,244,.3)" }}>
          <RefreshCw size={11} /> 刷新
        </button>
      </div>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))", gap: 10 }}>
        <StatCard icon={<Activity size={16} />} label="最近1h日志" value={lc.total} sub={`ERR ${lc.error} · WARN ${lc.warn}`} color={lc.error > 0 ? "#fc8181" : "#90cdf4"} />
        <StatCard icon={<Wrench size={16} />} label="工具调用" value={ts.calls} sub={`失败 ${ts.failures} (${ts.failure_rate}%)`} color={ts.failure_rate > 10 ? "#fc8181" : "#68d391"} />
        <StatCard icon={<Cpu size={16} />} label="LLM 调用" value={ls.calls} sub={`${ls.total_tokens} tokens`} color="#b794f4" />
        <StatCard icon={<Zap size={16} />} label="缓存命中率" value={`${ls.cache_hit_rate}%`} sub={`工具均耗 ${ts.avg_dur_ms}ms`} color="#f6e05e" />
      </div>

      <Section title="最近错误/警告" icon={<AlertTriangle size={13} />} empty={data.recent_errors.length === 0 ? "最近1小时无错误" : undefined}>
        {data.recent_errors.map((e, i) => (
          <div key={i} style={{ display: "flex", gap: 8, padding: "6px 8px", borderRadius: 5, background: e.level === "error" ? "rgba(252,129,129,.06)" : "rgba(246,224,94,.06)", fontSize: 12 }}>
            <span style={{ color: e.level === "error" ? "#fc8181" : "#f6e05e", flexShrink: 0, fontWeight: 700, fontSize: 10 }}>{e.level.toUpperCase()}</span>
            <span style={{ color: "var(--txt-dim)", flexShrink: 0, fontSize: 10 }}>{fmtTime(e.ts)}</span>
            <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{e.text}</span>
          </div>
        ))}
      </Section>

      <Section title="慢请求 (>2s)" icon={<Clock size={13} />} empty={data.slow_requests.length === 0 ? "最近1小时无慢请求" : undefined}>
        {data.slow_requests.map((r, i) => (
          <div key={i} style={{ display: "flex", gap: 8, padding: "6px 8px", borderRadius: 5, background: "rgba(246,224,94,.04)", fontSize: 12, fontFamily: "monospace" }}>
            <span style={{ color: "#f6e05e", fontWeight: 700, flexShrink: 0 }}>{(r.ms / 1000).toFixed(1)}s</span>
            <span style={{ color: "var(--txt-dim)", flexShrink: 0, fontSize: 10 }}>{fmtTime(r.ts)}</span>
            <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.path}</span>
          </div>
        ))}
      </Section>
    </div>
  );
}

function StatCard({ icon, label, value, sub, color }: { icon: React.ReactNode; label: string; value: React.ReactNode; sub: string; color: string }) {
  return (
    <div style={{ padding: 12, borderRadius: 8, background: "var(--bg-soft, rgba(255,255,255,.03))", border: "1px solid var(--border, rgba(255,255,255,.08))" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 6 }}>
        <span style={{ color }}>{icon}</span>
        <span style={{ fontSize: 11, color: "var(--txt-dim)" }}>{label}</span>
      </div>
      <div style={{ fontSize: 22, fontWeight: 800, color }}>{value}</div>
      <div style={{ fontSize: 10, color: "var(--txt-dim)", marginTop: 2 }}>{sub}</div>
    </div>
  );
}

function Section({ title, icon, children, empty }: { title: string; icon: React.ReactNode; children: React.ReactNode; empty?: string }) {
  return (
    <div>
      <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 6, fontSize: 12, fontWeight: 700, color: "var(--txt-dim)" }}>
        {icon} {title}
      </div>
      {empty ? (
        <div style={{ padding: 12, textAlign: "center", fontSize: 12, color: "var(--txt-dim)", background: "var(--bg-soft, rgba(255,255,255,.02))", borderRadius: 6 }}>{empty}</div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>{children}</div>
      )}
    </div>
  );
}

/* ---------- 原始日志 Tab ---------- */
function RawLogs() {
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [level, setLevel] = useState<LevelFilter>("all");
  const [cat, setCat] = useState<CatFilter>("all");
  const [keyword, setKeyword] = useState("");
  const [threadFilter, setThreadFilter] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const [expandedSeq, setExpandedSeq] = useState<number | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const maxSeq = useRef(0);

  useEffect(() => {
    fetch("/api/logs?limit=500").then((r) => r.json()).then((d) => {
      const list = (d.data?.logs || d.logs || []) as LogEntry[];
      setLogs(list);
      if (list.length) maxSeq.current = list[list.length - 1].seq;
    }).catch(() => {});
  }, []);

  useEffect(() => {
    const off = ws.on("logs", (data: any) => {
      if (paused) return;
      const entry = data as LogEntry;
      if (entry.seq <= maxSeq.current) return;
      maxSeq.current = entry.seq;
      setLogs((prev) => [...prev.slice(-999), entry]);
    });
    return off;
  }, [paused]);

  useEffect(() => {
    if (autoScroll && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [logs, autoScroll]);

  const filtered = useMemo(() => {
    return logs.filter((l) => {
      if (level !== "all" && l.level !== level) return false;
      if (cat !== "all" && l.f?.cat !== cat) return false;
      if (threadFilter && l.f?.thread !== threadFilter) return false;
      if (keyword && !l.text.toLowerCase().includes(keyword.toLowerCase())) return false;
      return true;
    });
  }, [logs, level, cat, threadFilter, keyword]);

  const exportLogs = useCallback(() => {
    const text = filtered.map((l) => {
      const fields = l.f ? " " + Object.entries(l.f).map(([k,v]) => `${k}=${v}`).join(" ") : "";
      return `[${fmtTime(l.ts)}] [${l.level.toUpperCase()}]${fields} ${l.text}`;
    }).join("\n");
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `axiom-logs-${Date.now()}.txt`; a.click();
    URL.revokeObjectURL(url);
  }, [filtered]);

  const toggleExpand = (seq: number) => {
    setExpandedSeq((prev) => prev === seq ? null : seq);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      {/* 工具栏：级别过滤 */}
      <div style={{ display: "flex", alignItems: "center", gap: 4, padding: "6px 12px", borderBottom: "1px solid var(--border, rgba(255,255,255,.08))", flexWrap: "wrap" }}>
        {LEVEL_FILTERS.map((f) => (
          <button key={f.id} onClick={() => setLevel(f.id)} style={{
            padding: "2px 8px", borderRadius: 4, fontSize: 11, cursor: "pointer",
            background: level === f.id ? "var(--accent-bg, rgba(99,102,241,.2))" : "transparent",
            color: level === f.id ? "var(--accent, #818cf8)" : "var(--txt-dim)",
            border: "1px solid " + (level === f.id ? "var(--accent, #818cf8)" : "transparent"),
          }}>{f.label}</button>
        ))}
        <span style={{ width: 1, height: 16, background: "var(--border, rgba(255,255,255,.1))", margin: "0 4px" }} />
        {CAT_FILTERS.map((f) => (
          <button key={f.id} onClick={() => setCat(f.id)} style={{
            padding: "2px 8px", borderRadius: 4, fontSize: 11, cursor: "pointer",
            background: cat === f.id ? "rgba(183,148,244,.15)" : "transparent",
            color: cat === f.id ? "#b794f4" : "var(--txt-dim)",
            border: "1px solid " + (cat === f.id ? "#b794f4" : "transparent"),
          }}>{f.label}</button>
        ))}
      </div>
      {/* 工具栏：搜索 + 线程过滤 + 操作 */}
      <div style={{ display: "flex", alignItems: "center", gap: 6, padding: "6px 12px", borderBottom: "1px solid var(--border, rgba(255,255,255,.05))", flexWrap: "wrap" }}>
        <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="搜索关键词…" style={{
          padding: "3px 8px", borderRadius: 4, fontSize: 11, background: "rgba(255,255,255,.05)",
          border: "1px solid var(--border, rgba(255,255,255,.1))", color: "var(--txt)", width: 140,
        }} />
        {threadFilter && (
          <span style={{ display: "inline-flex", alignItems: "center", gap: 4, padding: "2px 8px", borderRadius: 4, fontSize: 10, background: "rgba(99,179,237,.12)", color: "#63b3ed", border: "1px solid rgba(99,179,237,.3)" }}>
            <Filter size={10} /> #{threadFilter.slice(-8)}
            <button onClick={() => setThreadFilter(null)} style={{ background: "none", border: "none", color: "#63b3ed", cursor: "pointer", padding: 0, fontSize: 12 }}>✕</button>
          </span>
        )}
        <span style={{ fontSize: 10, color: "var(--txt-dim)" }}>{filtered.length} 条</span>
        <div style={{ flex: 1 }} />
        <button onClick={() => setPaused(!paused)} style={toolbarBtn} title={paused ? "恢复" : "暂停"}>
          {paused ? <Play size={12} /> : <Pause size={12} />}
        </button>
        <button onClick={() => setAutoScroll(!autoScroll)} style={{ ...toolbarBtn, color: autoScroll ? "#68d391" : "var(--txt-dim)" }} title="自动滚动">
          <ScrollText size={12} />
        </button>
        <button onClick={exportLogs} style={toolbarBtn} title="导出"><Download size={12} /></button>
        <button onClick={() => { setLogs([]); maxSeq.current = 0; }} style={toolbarBtn} title="清空"><Trash2 size={12} /></button>
      </div>
      {/* 日志流 */}
      <div ref={scrollRef} style={{ flex: 1, overflow: "auto", padding: "4px 8px", fontFamily: "'Cascadia Code','Fira Code',monospace", fontSize: 11, lineHeight: 1.6 }}>
        {filtered.length === 0 && <div style={{ color: "var(--txt-dim)", textAlign: "center", padding: 24 }}>暂无日志</div>}
        {filtered.map((l) => {
          const meta = LEVEL_META[l.level] || LEVEL_META.info;
          const expanded = expandedSeq === l.seq;
          return (
            <div key={l.seq} style={{ borderBottom: "1px solid rgba(255,255,255,.02)" }}>
              <div
                onClick={() => toggleExpand(l.seq)}
                style={{ display: "flex", gap: 6, padding: "2px 0", cursor: "pointer", alignItems: "flex-start" }}
              >
                <span style={{ color: "var(--txt-dim)", flexShrink: 0, opacity: .7, marginTop: 1 }}>
                  {expanded ? <ChevronDown size={10} /> : <ChevronRight size={10} />}
                </span>
                <span style={{ color: "var(--txt-dim)", flexShrink: 0, opacity: .7 }}>{fmtTime(l.ts)}</span>
                <span style={{ ...badgeStyle(meta.color), flexShrink: 0 }}>{meta.icon}{meta.label}</span>
                <span style={{ flex: 1, wordBreak: "break-all", color: "var(--txt)" }}>
                  {l.text}
                  <FieldBadges f={l.f} onThreadClick={setThreadFilter} />
                </span>
              </div>
              {expanded && (
                <div style={{ margin: "4px 0 6px 28px", padding: "8px 10px", borderRadius: 6, background: "rgba(0,0,0,.25)", border: "1px solid rgba(255,255,255,.06)", fontSize: 10 }}>
                  <div style={{ color: "var(--txt-dim)", marginBottom: 4, fontWeight: 700 }}>结构化字段</div>
                  <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-all", color: "#b794f4", fontSize: 10 }}>
                    {JSON.stringify(l.f || {}, null, 2)}
                  </pre>
                  <div style={{ color: "var(--txt-dim)", marginTop: 8, marginBottom: 4, fontWeight: 700 }}>完整日志</div>
                  <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-all", color: "var(--txt)", fontSize: 10 }}>{l.text}</pre>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}


/* ---------- 审计日志 Tab ---------- */
type AuditEntry = {
  timestamp: number; event_type?: string; user_id?: string; resource?: string;
  action?: string; status?: string; details?: Record<string, unknown>;
  ip_address?: string; user_agent?: string; trace_id?: string;
};
const AUDIT_STATUS_META: Record<string, { label: string; icon: React.ReactNode; color: string }> = {
  success: { label: "成功", icon: <CheckCircle size={11} />, color: "#1f9d61" },
  failure: { label: "失败", icon: <XCircle size={11} />, color: "#e24b4a" },
};
function AuditLogs() {
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<"all" | "success" | "failure">("all");
  const [keyword, setKeyword] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);

  const load = async () => {
    setLoading(true); setError(null);
    try {
      const r = await fetch("/api/security/audit?limit=200");
      const raw = await r.json();
      const d = raw.ok ? raw.data : raw;
      setEntries(d?.logs || []);
    } catch (e) { setError(e instanceof Error ? e.message : "加载失败"); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(); }, []);

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return entries.filter((e) => {
      if (statusFilter !== "all" && e.status !== statusFilter) return false;
      if (kw) {
        const text = `${e.action || ""} ${e.resource || ""} ${e.event_type || ""} ${e.user_id || ""} ${JSON.stringify(e.details || {})}`.toLowerCase();
        if (!text.includes(kw)) return false;
      }
      return true;
    });
  }, [entries, statusFilter, keyword]);

  const stats = useMemo(() => {
    let s = 0, f = 0;
    for (const e of entries) { if (e.status === "success") s++; else if (e.status === "failure") f++; }
    return { success: s, failure: f, total: entries.length };
  }, [entries]);

  const fmtAuditTime = (ts: number) => {
    const d = new Date(ts * 1000);
    return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", gap: 8, padding: 12 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <div style={{ display: "flex", gap: 4 }}>
          {(["all", "success", "failure"] as const).map((f) => (
            <button key={f} onClick={() => setStatusFilter(f)} style={{
              padding: "4px 10px", borderRadius: 6, border: "1px solid",
              borderColor: statusFilter === f ? "var(--accent, #4f6ef7)" : "transparent",
              background: statusFilter === f ? "var(--accent-bg, rgba(79,110,247,0.1))" : "transparent",
              color: statusFilter === f ? "var(--accent, #4f6ef7)" : "inherit",
              cursor: "pointer", fontSize: 12,
            }}>{f === "all" ? "全部" : f === "success" ? "成功" : "失败"}</button>
          ))}
        </div>
        <div style={{ flex: 1, minWidth: 120, position: "relative" }}>
          <Search size={12} style={{ position: "absolute", left: 8, top: "50%", transform: "translateY(-50%)", opacity: 0.5 }} />
          <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="搜索操作/资源/用户…" style={{
            width: "100%", padding: "5px 8px 5px 28px", borderRadius: 6,
            border: "1px solid var(--border, #e5e7eb)", background: "var(--surface)", fontSize: 12, boxSizing: "border-box",
          }} />
        </div>
        <button onClick={() => void load()} disabled={loading} style={{
          padding: "5px 10px", borderRadius: 6, border: "1px solid var(--border, #e5e7eb)",
          background: "var(--btn-bg, #f9fafb)", cursor: loading ? "wait" : "pointer", fontSize: 12,
          display: "flex", alignItems: "center", gap: 4,
        }}><RefreshCw size={12} style={{ animation: loading ? "spin 1s linear infinite" : "none" }} />刷新</button>
      </div>
      <div style={{ display: "flex", gap: 16, padding: "6px 10px", background: "var(--card-bg, #f9fafb)", borderRadius: 6, fontSize: 12 }}>
        <span><Shield size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />共 {stats.total} 条</span>
        <span style={{ color: "#1f9d61" }}><CheckCircle size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />成功 {stats.success}</span>
        <span style={{ color: "#e24b4a" }}><XCircle size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />失败 {stats.failure}</span>
        <span style={{ marginLeft: "auto", opacity: 0.6 }}>显示 {filtered.length} 条</span>
      </div>
      <div style={{ flex: 1, overflowY: "auto", border: "1px solid var(--border, #e5e7eb)", borderRadius: 6, background: "var(--log-bg, #fafafa)", fontFamily: "ui-monospace, monospace", fontSize: 11, lineHeight: 1.5 }}>
        {loading && entries.length === 0 && <div style={{ padding: 20, textAlign: "center", opacity: 0.6 }}>加载审计日志…</div>}
        {error && <div style={{ padding: 20, textAlign: "center", color: "#e24b4a" }}><AlertCircle size={16} style={{ verticalAlign: "-3px", marginRight: 6 }} />{error}<button onClick={() => void load()} style={{ marginLeft: 8, padding: "2px 8px", fontSize: 11, cursor: "pointer" }}>重试</button></div>}
        {!loading && !error && filtered.length === 0 && <div style={{ padding: 20, textAlign: "center", opacity: 0.6 }}><Info size={16} style={{ verticalAlign: "-3px", marginRight: 6 }} />{entries.length === 0 ? "暂无审计日志" : "没有匹配的日志"}</div>}
        {filtered.map((e, idx) => {
          const meta = AUDIT_STATUS_META[e.status || ""];
          const isExp = expanded === idx;
          return (
            <div key={idx} onClick={() => setExpanded(isExp ? null : idx)} style={{ padding: "4px 10px", borderBottom: "1px solid var(--border, #eee)", cursor: "pointer", background: isExp ? "var(--accent-bg, rgba(79,110,247,0.05))" : "transparent" }}>
              <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
                <span style={{ opacity: 0.5, flexShrink: 0 }}>{fmtAuditTime(e.timestamp)}</span>
                {meta && <span style={{ color: meta.color, flexShrink: 0, display: "flex", alignItems: "center", gap: 2 }}>{meta.icon}{meta.label}</span>}
                {e.event_type && <span style={{ opacity: 0.7, flexShrink: 0 }}>[{e.event_type}]</span>}
                <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{e.action || e.resource || "（无操作描述）"}</span>
                {e.user_id && <span style={{ opacity: 0.5, flexShrink: 0 }}>{e.user_id}</span>}
              </div>
              {isExp && <div style={{ marginTop: 4, padding: "6px 8px", background: "rgba(0,0,0,0.03)", borderRadius: 4, whiteSpace: "pre-wrap", wordBreak: "break-all" }}>
                {e.resource && <div><b>资源：</b>{e.resource}</div>}
                {e.ip_address && <div><b>IP：</b>{e.ip_address}</div>}
                {e.trace_id && <div><b>Trace ID：</b>{e.trace_id}</div>}
                {e.details && Object.keys(e.details).length > 0 && <div><b>详情：</b>{JSON.stringify(e.details, null, 2)}</div>}
              </div>}
            </div>
          );
        })}
      </div>
      <style>{`@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }`}</style>
    </div>
  );
}

const toolbarBtn: React.CSSProperties = {
  padding: "3px 6px", borderRadius: 4, background: "transparent", border: "none",
  cursor: "pointer", color: "var(--txt-dim)", display: "inline-flex", alignItems: "center",
};

/* ---------- 主组件（双 Tab） ---------- */
export default function RuntimeLogsPane() {
  const [tab, setTab] = useState<"overview" | "raw" | "audit">("overview");
  const [health, setHealth] = useState<HealthData | null>(null);

  const loadHealth = useCallback(() => {
    fetch("/api/health").then((r) => r.json()).then((d) => {
      setHealth((d.data || d) as HealthData);
    }).catch(() => {});
  }, []);

  useEffect(() => {
    loadHealth();
    const t = setInterval(loadHealth, 10000);
    return () => clearInterval(t);
  }, [loadHealth]);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      <div style={{ display: "flex", borderBottom: "1px solid var(--border, rgba(255,255,255,.08))" }}>
        <button onClick={() => setTab("overview")} style={tabBtn(tab === "overview")}>
          <Activity size={12} /> 运行概览
        </button>
        <button onClick={() => setTab("raw")} style={tabBtn(tab === "raw")}>
          <Terminal size={12} /> 原始日志
        </button>
        <button onClick={() => setTab("audit")} style={tabBtn(tab === "audit")}>
          <Shield size={12} /> 审计日志
        </button>
      </div>
      <div style={{ flex: 1, overflow: "hidden" }}>
        {tab === "overview" ? <HealthOverview data={health} onRefresh={loadHealth} /> : tab === "raw" ? <RawLogs /> : <AuditLogs />}
      </div>
    </div>
  );
}

function tabBtn(active: boolean): React.CSSProperties {
  return {
    flex: 1, padding: "10px 16px", background: "transparent", border: "none",
    cursor: "pointer", fontSize: 13, fontWeight: active ? 700 : 500,
    color: active ? "var(--accent, #818cf8)" : "var(--txt-dim)",
    borderBottom: active ? "2px solid var(--accent, #818cf8)" : "2px solid transparent",
    display: "flex", alignItems: "center", justifyContent: "center", gap: 6,
  };
}

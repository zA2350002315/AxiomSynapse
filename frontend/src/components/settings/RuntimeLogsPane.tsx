import { useEffect, useMemo, useRef, useState, useCallback } from "react";
import { ws } from "../../lib/ws";
import {
  ScrollText, Pause, Play, Trash2, Download,
  CheckCircle, XCircle, AlertTriangle, Info, RefreshCw, Terminal,
  Activity, Cpu, Zap, Clock, Wrench,
} from "../../lib/icons";

/* ================= 运行健康面板（双 Tab） =================
   Tab1 概览：/api/health 聚合统计（状态/模型/错误/慢请求/工具/LLM）
   Tab2 原始日志：GET /api/logs + WS logs 实时流（级别过滤/搜索/暂停/导出） */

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

const LEVEL_META: Record<string, { label: string; icon: React.ReactNode; color: string; bg: string }> = {
  ok:    { label: "OK",    icon: <CheckCircle size={10} />,    color: "#68d391", bg: "rgba(104,211,145,.1)" },
  error: { label: "ERR",   icon: <XCircle size={10} />,       color: "#fc8181", bg: "rgba(252,129,129,.1)" },
  warn:  { label: "WARN",  icon: <AlertTriangle size={10} />, color: "#f6e05e", bg: "rgba(246,224,94,.1)" },
  info:  { label: "INFO",  icon: <Info size={10} />,          color: "#90cdf4", bg: "rgba(144,205,244,.1)" },
};

const FILTERS: { id: LevelFilter; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "info", label: "INFO" },
  { id: "ok", label: "OK" },
  { id: "warn", label: "WARN" },
  { id: "error", label: "ERR" },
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
});

function FieldBadges({ f }: { f?: Record<string, unknown> }) {
  if (!f) return null;
  const badges: React.ReactNode[] = [];
  if (f.tool) badges.push(<span key="tool" style={badgeStyle("#b794f4")}>{String(f.tool)}</span>);
  if (f.cat) badges.push(<span key="cat" style={badgeStyle("#90cdf4")}>{String(f.cat)}</span>);
  if (typeof f.dur_ms === "number") {
    const v = f.dur_ms;
    badges.push(<span key="dur" style={badgeStyle(v > 2000 ? "#fc8181" : "#68d391")}>{v < 1000 ? `${v}ms` : `${(v/1000).toFixed(1)}s`}</span>);
  }
  if (typeof f.total_tokens === "number") badges.push(<span key="tok" style={badgeStyle("#f6e05e")}>{f.total_tokens}tok</span>);
  if (typeof f.in === "number") badges.push(<span key="in" style={badgeStyle("#90cdf4")}>in={f.in}</span>);
  if (typeof f.out === "number") badges.push(<span key="out" style={badgeStyle("#68d391")}>out={f.out}</span>);
  return <span style={{ display: "inline-flex", gap: 4, marginLeft: 8 }}>{badges}</span>;
}

/* ---------- 概览 Tab ---------- */
function HealthOverview({ data, onRefresh }: { data: HealthData | null; onRefresh: () => void }) {
  if (!data) return <div style={{ padding: 24, textAlign: "center", color: "var(--txt-dim)" }}>加载中…</div>;
  const lc = data.log_counts;
  const ts = data.tool_stats;
  const ls = data.llm_stats;

  return (
    <div style={{ padding: 16, display: "flex", flexDirection: "column", gap: 14 }}>
      {/* 状态行 */}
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

      {/* 统计卡片 */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))", gap: 10 }}>
        <StatCard icon={<Activity size={16} />} label="最近1h日志" value={lc.total} sub={`ERR ${lc.error} · WARN ${lc.warn}`} color={lc.error > 0 ? "#fc8181" : "#90cdf4"} />
        <StatCard icon={<WrenchIcon />} label="工具调用" value={ts.calls} sub={`失败 ${ts.failures} (${ts.failure_rate}%)`} color={ts.failure_rate > 10 ? "#fc8181" : "#68d391"} />
        <StatCard icon={<Cpu size={16} />} label="LLM 调用" value={ls.calls} sub={`${ls.total_tokens} tokens`} color="#b794f4" />
        <StatCard icon={<Zap size={16} />} label="缓存命中率" value={`${ls.cache_hit_rate}%`} sub={`工具均耗 ${ts.avg_dur_ms}ms`} color="#f6e05e" />
      </div>

      {/* 最近错误 */}
      <Section title="最近错误/警告" icon={<AlertTriangle size={13} />} empty={data.recent_errors.length === 0 ? "最近1小时无错误" : undefined}>
        {data.recent_errors.map((e, i) => (
          <div key={i} style={{ display: "flex", gap: 8, padding: "6px 8px", borderRadius: 5, background: e.level === "error" ? "rgba(252,129,129,.06)" : "rgba(246,224,94,.06)", fontSize: 12 }}>
            <span style={{ color: e.level === "error" ? "#fc8181" : "#f6e05e", flexShrink: 0, fontWeight: 700, fontSize: 10 }}>{e.level.toUpperCase()}</span>
            <span style={{ color: "var(--txt-dim)", flexShrink: 0, fontSize: 10 }}>{fmtTime(e.ts)}</span>
            <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{e.text}</span>
          </div>
        ))}
      </Section>

      {/* 慢请求 */}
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

function WrenchIcon() { return <Wrench size={16} />; }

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
  const [keyword, setKeyword] = useState("");
  const [paused, setPaused] = useState(false);
  const [autoScroll, setAutoScroll] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);
  const maxSeq = useRef(0);

  // 加载历史
  useEffect(() => {
    fetch("/api/logs?limit=300").then((r) => r.json()).then((d) => {
      const list = (d.data?.logs || d.logs || []) as LogEntry[];
      setLogs(list);
      if (list.length) maxSeq.current = list[list.length - 1].seq;
    }).catch(() => {});
  }, []);

  // WS 实时
  useEffect(() => {
    const off = ws.on("logs", (data: any) => {
      if (paused) return;
      const entry = data as LogEntry;
      if (entry.seq <= maxSeq.current) return;
      maxSeq.current = entry.seq;
      setLogs((prev) => [...prev.slice(-499), entry]);
    });
    return off;
  }, [paused]);

  // 自动滚动
  useEffect(() => {
    if (autoScroll && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [logs, autoScroll]);

  const filtered = useMemo(() => {
    return logs.filter((l) => {
      if (level !== "all" && l.level !== level) return false;
      if (keyword && !l.text.toLowerCase().includes(keyword.toLowerCase())) return false;
      return true;
    });
  }, [logs, level, keyword]);

  const exportLogs = useCallback(() => {
    const text = filtered.map((l) => `[${fmtTime(l.ts)}] [${l.level.toUpperCase()}] ${l.text}`).join("\n");
    const blob = new Blob([text], { type: "text/plain" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = `axiom-logs-${Date.now()}.txt`; a.click();
    URL.revokeObjectURL(url);
  }, [filtered]);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      {/* 工具栏 */}
      <div style={{ display: "flex", alignItems: "center", gap: 6, padding: "8px 12px", borderBottom: "1px solid var(--border, rgba(255,255,255,.08))", flexWrap: "wrap" }}>
        {FILTERS.map((f) => (
          <button key={f.id} onClick={() => setLevel(f.id)} style={{
            padding: "2px 8px", borderRadius: 4, fontSize: 11, cursor: "pointer",
            background: level === f.id ? "var(--accent-bg, rgba(99,102,241,.2))" : "transparent",
            color: level === f.id ? "var(--accent, #818cf8)" : "var(--txt-dim)",
            border: "1px solid " + (level === f.id ? "var(--accent, #818cf8)" : "transparent"),
          }}>{f.label}</button>
        ))}
        <div style={{ flex: 1 }} />
        <input value={keyword} onChange={(e) => setKeyword(e.target.value)} placeholder="搜索…" style={{
          padding: "3px 8px", borderRadius: 4, fontSize: 11, background: "rgba(255,255,255,.05)",
          border: "1px solid var(--border, rgba(255,255,255,.1))", color: "var(--txt)", width: 120,
        }} />
        <button onClick={() => setPaused(!paused)} style={toolbarBtn} title={paused ? "恢复" : "暂停"}>
          {paused ? <Play size={12} /> : <Pause size={12} />}
        </button>
        <button onClick={() => setAutoScroll(!autoScroll)} style={{ ...toolbarBtn, color: autoScroll ? "#68d391" : "var(--txt-dim)" }} title="自动滚动">
          <ScrollText size={12} />
        </button>
        <button onClick={exportLogs} style={toolbarBtn} title="导出"><Download size={12} /></button>
        <button onClick={() => setLogs([])} style={toolbarBtn} title="清空"><Trash2 size={12} /></button>
      </div>
      {/* 日志流 */}
      <div ref={scrollRef} style={{ flex: 1, overflow: "auto", padding: "8px 12px", fontFamily: "'Cascadia Code','Fira Code',monospace", fontSize: 11, lineHeight: 1.6 }}>
        {filtered.length === 0 && <div style={{ color: "var(--txt-dim)", textAlign: "center", padding: 24 }}>暂无日志</div>}
        {filtered.map((l) => {
          const meta = LEVEL_META[l.level] || LEVEL_META.info;
          return (
            <div key={l.seq} style={{ display: "flex", gap: 6, padding: "1px 0", borderBottom: "1px solid rgba(255,255,255,.02)" }}>
              <span style={{ color: "var(--txt-dim)", flexShrink: 0, opacity: .7 }}>{fmtTime(l.ts)}</span>
              <span style={{ ...badgeStyle(meta.color), flexShrink: 0 }}>{meta.icon}{meta.label}</span>
              <span style={{ flex: 1, wordBreak: "break-all", color: "var(--txt)" }}>{l.text}<FieldBadges f={l.f} /></span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

const toolbarBtn: React.CSSProperties = {
  padding: "3px 6px", borderRadius: 4, background: "transparent", border: "none",
  cursor: "pointer", color: "var(--txt-dim)", display: "inline-flex", alignItems: "center",
};

/* ---------- 主组件（双 Tab） ---------- */
export default function RuntimeLogsPane() {
  const [tab, setTab] = useState<"overview" | "raw">("overview");
  const [health, setHealth] = useState<HealthData | null>(null);

  const loadHealth = useCallback(() => {
    fetch("/api/health").then((r) => r.json()).then((d) => {
      setHealth((d.data || d) as HealthData);
    }).catch(() => {});
  }, []);

  useEffect(() => {
    loadHealth();
    const t = setInterval(loadHealth, 10000); // 概览每10s自动刷新
    return () => clearInterval(t);
  }, [loadHealth]);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%" }}>
      {/* Tab 切换 */}
      <div style={{ display: "flex", borderBottom: "1px solid var(--border, rgba(255,255,255,.08))" }}>
        <button onClick={() => setTab("overview")} style={tabBtn(tab === "overview")}>
          <Activity size={12} /> 运行概览
        </button>
        <button onClick={() => setTab("raw")} style={tabBtn(tab === "raw")}>
          <Terminal size={12} /> 原始日志
        </button>
      </div>
      <div style={{ flex: 1, overflow: "hidden" }}>
        {tab === "overview" ? <HealthOverview data={health} onRefresh={loadHealth} /> : <RawLogs />}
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

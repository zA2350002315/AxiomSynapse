import { useEffect, useMemo, useRef, useState } from "react";
import { Shield, CheckCircle, XCircle, AlertCircle, Info, RefreshCw, Search } from "../../lib/icons";

/* ================= 审计日志 =================
   数据源：GET /api/security/audit（后端统一响应格式 {ok, request_id, data}）
   功能：审计日志列表 + 状态过滤 + 关键词搜索 + 手动刷新 */

type AuditEntry = {
  timestamp: number;
  timestamp_iso?: string;
  event_type?: string;
  user_id?: string;
  resource?: string;
  action?: string;
  status?: string; // success/failure
  details?: Record<string, unknown>;
  ip_address?: string;
  user_agent?: string;
  trace_id?: string;
};

type StatusFilter = "all" | "success" | "failure";

const STATUS_META: Record<string, { label: string; icon: React.ReactNode; color: string }> = {
  success: { label: "成功", icon: <CheckCircle size={11} />, color: "#1f9d61" },
  failure: { label: "失败", icon: <XCircle size={11} />, color: "#e24b4a" },
};

const FILTERS: { id: StatusFilter; label: string }[] = [
  { id: "all", label: "全部" },
  { id: "success", label: "成功" },
  { id: "failure", label: "失败" },
];

function fmtTime(ts: number): string {
  const d = new Date(ts * 1000);
  return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export default function LogsPane() {
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [keyword, setKeyword] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const r = await fetch("/api/security/audit?limit=200");
      const raw = await r.json();
      const d = raw.ok ? raw.data : raw;
      setEntries(d?.logs || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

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
    let success = 0, failure = 0;
    for (const e of entries) {
      if (e.status === "success") success++;
      else if (e.status === "failure") failure++;
    }
    return { success, failure, total: entries.length };
  }, [entries]);

  return (
    <div className="logs-pane" style={{ display: "flex", flexDirection: "column", height: "100%", gap: 8 }}>
      {/* 顶部工具栏 */}
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <div style={{ display: "flex", gap: 4 }}>
          {FILTERS.map((f) => (
            <button
              key={f.id}
              onClick={() => setStatusFilter(f.id)}
              style={{
                padding: "4px 10px",
                borderRadius: 6,
                border: "1px solid",
                borderColor: statusFilter === f.id ? "#4f6ef7" : "transparent",
                background: statusFilter === f.id ? "rgba(79,110,247,0.1)" : "transparent",
                color: statusFilter === f.id ? "#4f6ef7" : "inherit",
                cursor: "pointer",
                fontSize: 12,
              }}
            >
              {f.label}
            </button>
          ))}
        </div>
        <div style={{ flex: 1, minWidth: 120, position: "relative" }}>
          <Search size={12} style={{ position: "absolute", left: 8, top: "50%", transform: "translateY(-50%)", opacity: 0.5 }} />
          <input
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            placeholder="搜索操作/资源/用户…"
            style={{
              width: "100%",
              padding: "5px 8px 5px 28px",
              borderRadius: 6,
              border: "1px solid var(--border, #e5e7eb)",
              background: "var(--input-bg, #fff)",
              fontSize: 12,
              boxSizing: "border-box",
            }}
          />
        </div>
        <button
          onClick={() => void load()}
          disabled={loading}
          style={{
            padding: "5px 10px",
            borderRadius: 6,
            border: "1px solid var(--border, #e5e7eb)",
            background: "var(--btn-bg, #f9fafb)",
            cursor: loading ? "wait" : "pointer",
            fontSize: 12,
            display: "flex",
            alignItems: "center",
            gap: 4,
          }}
        >
          <RefreshCw size={12} style={{ animation: loading ? "spin 1s linear infinite" : "none" }} />
          刷新
        </button>
      </div>

      {/* 汇总条 */}
      <div style={{ display: "flex", gap: 16, padding: "6px 10px", background: "var(--card-bg, #f9fafb)", borderRadius: 6, fontSize: 12 }}>
        <span><Shield size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} /> 共 {stats.total} 条</span>
        <span style={{ color: "#1f9d61" }}><CheckCircle size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} /> 成功 {stats.success}</span>
        <span style={{ color: "#e24b4a" }}><XCircle size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} /> 失败 {stats.failure}</span>
        <span style={{ marginLeft: "auto", opacity: 0.6 }}>显示 {filtered.length} 条</span>
      </div>

      {/* 日志列表 */}
      <div
        ref={boxRef}
        style={{
          flex: 1,
          overflowY: "auto",
          border: "1px solid var(--border, #e5e7eb)",
          borderRadius: 6,
          background: "var(--log-bg, #fafafa)",
          fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
          fontSize: 11,
          lineHeight: 1.5,
        }}
      >
        {loading && entries.length === 0 && (
          <div style={{ padding: 20, textAlign: "center", opacity: 0.6 }}>加载审计日志…</div>
        )}
        {error && (
          <div style={{ padding: 20, textAlign: "center", color: "#e24b4a" }}>
            <AlertCircle size={16} style={{ verticalAlign: "-3px", marginRight: 6 }} />
            {error}
            <button onClick={() => void load()} style={{ marginLeft: 8, padding: "2px 8px", fontSize: 11, cursor: "pointer" }}>重试</button>
          </div>
        )}
        {!loading && !error && filtered.length === 0 && (
          <div style={{ padding: 20, textAlign: "center", opacity: 0.6 }}>
            <Info size={16} style={{ verticalAlign: "-3px", marginRight: 6 }} />
            {entries.length === 0 ? "暂无审计日志" : "没有匹配的日志"}
          </div>
        )}
        {filtered.map((e, idx) => {
          const meta = STATUS_META[e.status || ""];
          const isExpanded = expanded === idx;
          return (
            <div
              key={idx}
              onClick={() => setExpanded(isExpanded ? null : idx)}
              style={{
                padding: "4px 10px",
                borderBottom: "1px solid var(--border, #eee)",
                cursor: "pointer",
                background: isExpanded ? "rgba(79,110,247,0.05)" : "transparent",
              }}
            >
              <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
                <span style={{ opacity: 0.5, flexShrink: 0 }}>{fmtTime(e.timestamp)}</span>
                {meta && (
                  <span style={{ color: meta.color, flexShrink: 0, display: "flex", alignItems: "center", gap: 2 }}>
                    {meta.icon}{meta.label}
                  </span>
                )}
                {e.event_type && <span style={{ opacity: 0.7, flexShrink: 0 }}>[{e.event_type}]</span>}
                <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {e.action || e.resource || "（无操作描述）"}
                </span>
                {e.user_id && <span style={{ opacity: 0.5, flexShrink: 0 }}>{e.user_id}</span>}
              </div>
              {isExpanded && (
                <div style={{ marginTop: 4, padding: "6px 8px", background: "rgba(0,0,0,0.03)", borderRadius: 4, whiteSpace: "pre-wrap", wordBreak: "break-all" }}>
                  {e.resource && <div><b>资源：</b>{e.resource}</div>}
                  {e.ip_address && <div><b>IP：</b>{e.ip_address}</div>}
                  {e.trace_id && <div><b>Trace ID：</b>{e.trace_id}</div>}
                  {e.details && Object.keys(e.details).length > 0 && (
                    <div><b>详情：</b>{JSON.stringify(e.details, null, 2)}</div>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>

      <style>{`
        @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
      `}</style>
    </div>
  );
}

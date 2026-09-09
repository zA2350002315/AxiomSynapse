import { useEffect, useState } from "react";
import { fetchReplayDetail, fetchReplays } from "../../lib/api";
import { toast } from "../../store/ui";
import { Card, Chip, Empty, ErrorState, Skeleton } from "../ui";

/* ================= 会话回放 =================
   左右分栏：左侧列表（搜索+分页），右侧详情（turn 时间线）
   适配后端 turns 格式：每轮包含 user_input/assistant_output/tool_calls/统计 */

interface ReplayTurn {
  turn_id: string;
  user_input: string;
  assistant_output: string | null;
  error: string | null;
  tool_calls: Array<{ name: string; args: unknown; result?: unknown }>;
  llm_calls: unknown[];
  start_time: number;
  end_time: number;
  duration: number;
  total_tokens: number;
  total_cost: number;
  status: string;
}

interface ReplaySessionData {
  session_id: string;
  turns?: ReplayTurn[];
  metadata?: Record<string, unknown> & { title?: string };
  created_at?: string;
  updated_at?: string;
  turn_count?: number;
  total_duration?: number;
  total_tokens?: number;
  total_cost?: number;
}

function formatDate(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms.toFixed(0)}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.floor(ms / 60000)}m ${Math.floor((ms % 60000) / 1000)}s`;
}

function formatTokens(n: number): string {
  if (n < 1000) return String(n);
  return `${(n / 1000).toFixed(1)}k`;
}

function TurnBlock({ turn, index }: { turn: ReplayTurn; index: number }) {
  const [expanded, setExpanded] = useState(true);
  const hasTools = turn.tool_calls && turn.tool_calls.length > 0;
  const hasError = !!turn.error;
  const statusColor = turn.status === "success" ? "#22c55e" : turn.status === "error" ? "#ef4444" : "#f59e0b";

  return (
    <div style={{ marginBottom: 12, border: "1px solid var(--border, #e5e7eb)", borderRadius: 8, overflow: "hidden" }}>
      {/* Turn 头部 */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "8px 12px",
          background: "var(--bg-secondary, #f9fafb)",
          borderBottom: expanded ? "1px solid var(--border, #e5e7eb)" : "none",
          cursor: "pointer",
        }}
        onClick={() => setExpanded(!expanded)}
      >
        <span style={{ fontSize: 11, fontWeight: 600, opacity: 0.6 }}>#{index + 1}</span>
        <span style={{
          width: 6, height: 6, borderRadius: "50%",
          background: statusColor, flexShrink: 0,
        }} />
        <span style={{ fontSize: 12, fontWeight: 500, flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {turn.user_input.slice(0, 50)}{turn.user_input.length > 50 ? "…" : ""}
        </span>
        <span style={{ fontSize: 10, opacity: 0.5 }}>{formatDuration(turn.duration)}</span>
        {turn.total_tokens > 0 && <span style={{ fontSize: 10, opacity: 0.5 }}>{formatTokens(turn.total_tokens)} tok</span>}
        {hasTools && <Chip tone="muted">🔧 {turn.tool_calls.length}</Chip>}
        <span style={{ fontSize: 10, opacity: 0.4, transform: expanded ? "rotate(90deg)" : "none", transition: "transform 0.15s" }}>▶</span>
      </div>

      {/* Turn 内容 */}
      {expanded && (
        <div style={{ padding: "10px 12px" }}>
          {/* 用户消息 */}
          <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 8 }}>
            <div style={{
              maxWidth: "85%",
              padding: "8px 12px",
              borderRadius: "12px 12px 2px 12px",
              backgroundColor: "var(--accent, #3b82f6)",
              color: "#fff",
              fontSize: 13,
              lineHeight: 1.5,
              wordBreak: "break-word",
              whiteSpace: "pre-wrap",
            }}>
              {turn.user_input}
            </div>
          </div>

          {/* 工具调用 */}
          {hasTools && turn.tool_calls.map((tc, i) => (
            <div key={i} style={{
              margin: "4px 0 8px",
              padding: "8px 10px",
              borderRadius: 6,
              backgroundColor: "rgba(59,130,246,0.06)",
              border: "1px solid rgba(59,130,246,0.15)",
              fontSize: 12,
            }}>
              <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 4 }}>
                <span>🔧</span>
                <span style={{ fontWeight: 600, fontFamily: "monospace" }}>{tc.name}</span>
              </div>
              <details style={{ fontSize: 11, opacity: 0.7 }}>
                <summary style={{ cursor: "pointer" }}>参数 / 结果</summary>
                <pre style={{ marginTop: 4, whiteSpace: "pre-wrap", wordBreak: "break-all", maxHeight: 200, overflowY: "auto" }}>
                  {JSON.stringify(tc, null, 2).slice(0, 2000)}
                </pre>
              </details>
            </div>
          ))}

          {/* 错误 */}
          {hasError && (
            <div style={{
              margin: "4px 0 8px",
              padding: "8px 10px",
              borderRadius: 6,
              backgroundColor: "rgba(239,68,68,0.06)",
              border: "1px solid rgba(239,68,68,0.2)",
              fontSize: 12,
              color: "#ef4444",
            }}>
              ⚠ {turn.error}
            </div>
          )}

          {/* Assistant 回复 */}
          {turn.assistant_output && (
            <div style={{ display: "flex", justifyContent: "flex-start", marginBottom: 4 }}>
              <div style={{
                maxWidth: "85%",
                padding: "8px 12px",
                borderRadius: "12px 12px 12px 2px",
                backgroundColor: "var(--bg-secondary, #f3f4f6)",
                fontSize: 13,
                lineHeight: 1.5,
                wordBreak: "break-word",
                whiteSpace: "pre-wrap",
              }}>
                {turn.assistant_output}
              </div>
            </div>
          )}

          {/* Turn 底部统计 */}
          <div style={{ display: "flex", gap: 12, marginTop: 6, fontSize: 10, opacity: 0.45, flexWrap: "wrap" }}>
            <span>⏱ {formatDuration(turn.duration)}</span>
            {turn.total_tokens > 0 && <span>📊 {formatTokens(turn.total_tokens)} tokens</span>}
            {turn.total_cost > 0 && <span>💰 ${turn.total_cost.toFixed(4)}</span>}
            <span>status: {turn.status}</span>
          </div>
        </div>
      )}
    </div>
  );
}

export default function ReplaysPane() {
  const [sessions, setSessions] = useState<ReplaySessionData[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notEnabled, setNotEnabled] = useState(false);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);
  const [searchQ, setSearchQ] = useState("");
  const [searchInput, setSearchInput] = useState("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ReplaySessionData | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadList = (p = 1, q = "") => {
    setLoading(true);
    setError(null);
    setNotEnabled(false);
    fetchReplays(p, 20, q)
      .then((d: any) => {
        setSessions(d.sessions || []);
        setTotal(d.total || 0);
        setTotalPages(d.total_pages || 1);
        setPage(d.page || 1);
      })
      .catch((e) => {
        const msg = (e as Error)?.message || "";
        if (msg.includes("未启用") || msg.includes("503") || msg.includes("SERVICE_UNAVAILABLE")) {
          setNotEnabled(true);
        } else {
          setError(msg || "加载失败");
        }
      })
      .finally(() => setLoading(false));
  };

  useEffect(() => loadList(1, ""), []);

  const loadDetail = (id: string) => {
    setSelectedId(id);
    setDetailLoading(true);
    setDetail(null);
    fetchReplayDetail(id)
      .then((d: any) => setDetail(d))
      .catch((e) => {
        toast(`加载详情失败：${(e as Error)?.message || e}`);
        setSelectedId(null);
      })
      .finally(() => setDetailLoading(false));
  };

  if (notEnabled) {
    return (
      <div className="set-pane">
        <Card title="会话回放">
          <div style={{ textAlign: "center", padding: "40px 20px" }}>
            <div style={{ fontSize: 48, marginBottom: 12 }}>📼</div>
            <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 8 }}>会话回放未启用</div>
            <div style={{ fontSize: 13, opacity: 0.6, maxWidth: 400, margin: "0 auto", lineHeight: 1.6 }}>
              后端 replay_manager 未配置。<br />
              请在后端配置中启用会话回放，重启服务后重试。
            </div>
            <button className="w-edit" style={{ marginTop: 16 }} onClick={() => loadList(1, "")}>↻ 重试</button>
          </div>
        </Card>
      </div>
    );
  }

  if (loading) return <div className="set-pane"><Skeleton variant="list" rows={5} /></div>;
  if (error) return <div className="set-pane"><ErrorState message={error} onRetry={() => loadList(page, searchQ)} /></div>;

  return (
    <div className="set-pane">
      <div style={{ display: "grid", gridTemplateColumns: "320px 1fr", gap: 12, minHeight: 500 }}>
        {/* 左侧：会话列表 */}
        <Card title={`回放列表（${total}）`}>
          <div style={{ display: "flex", gap: 6, marginBottom: 10 }}>
            <input
              className="inp"
              placeholder="搜索…"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  const q = searchInput.trim();
                  setSearchQ(q);
                  loadList(1, q);
                }
              }}
              style={{ flex: 1, fontSize: 12 }}
            />
            <button className="w-edit" style={{ fontSize: 11, padding: "2px 8px" }} onClick={() => loadList(page, searchQ)}>↻</button>
          </div>

          {sessions.length === 0 ? (
            <Empty icon="📼" text={searchQ ? "无匹配结果，换个关键词试试" : "开始聊天后会话会自动记录到这里"} />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 450, overflowY: "auto" }}>
              {sessions.map((s) => {
                const title = (s.metadata?.title as string) || s.session_id || "未命名";
                const turnCount = s.turn_count || s.turns?.length || 0;
                const isActive = selectedId === s.session_id;
                return (
                  <div
                    key={s.session_id || String(s)}
                    onClick={() => loadDetail(s.session_id)}
                    style={{
                      padding: "8px 10px",
                      borderRadius: 6,
                      cursor: "pointer",
                      backgroundColor: isActive ? "var(--accent-bg)" : "transparent",
                      border: isActive ? "1px solid var(--accent)" : "1px solid transparent",
                      transition: "background-color 0.15s",
                    }}
                  >
                    <div style={{ fontSize: 13, fontWeight: isActive ? 600 : 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      💬 {title}
                    </div>
                    <div style={{ fontSize: 10, opacity: 0.5, marginTop: 2, display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <span>{formatDate(s.created_at || s.updated_at)}</span>
                      <span>{turnCount} 轮</span>
                      {s.total_tokens && s.total_tokens > 0 && <span>{formatTokens(s.total_tokens)} tok</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {totalPages > 1 && (
            <div style={{ display: "flex", justifyContent: "center", alignItems: "center", gap: 8, marginTop: 10, fontSize: 11 }}>
              <button className="w-edit" disabled={page <= 1} onClick={() => loadList(page - 1, searchQ)} style={{ fontSize: 11, padding: "2px 8px" }}>上一页</button>
              <span style={{ opacity: 0.6 }}>{page}/{totalPages}</span>
              <button className="w-edit" disabled={page >= totalPages} onClick={() => loadList(page + 1, searchQ)} style={{ fontSize: 11, padding: "2px 8px" }}>下一页</button>
            </div>
          )}
        </Card>

        {/* 右侧：会话详情 */}
        <Card
          title={detail ? ((detail.metadata?.title as string) || detail.session_id || "会话详情") : "会话详情"}
          desc={detail ? `${detail.turn_count || detail.turns?.length || 0} 轮 · ${formatDate(detail.created_at)}` : "选择左侧会话查看详情"}
        >
          {detailLoading ? (
            <div style={{ textAlign: "center", padding: 40, opacity: 0.5 }}>加载中…</div>
          ) : !detail ? (
            <Empty icon="👈" text="选择左侧会话查看回放详情" />
          ) : (detail.turns?.length || 0) === 0 ? (
            <Empty icon="💬" text="该会话没有消息记录" />
          ) : (
            <>
              {/* 会话统计 */}
              <div style={{
                display: "flex",
                gap: 16,
                padding: "10px 12px",
                marginBottom: 12,
                background: "var(--bg-secondary, #f9fafb)",
                borderRadius: 8,
                fontSize: 12,
                flexWrap: "wrap",
              }}>
                <span>📊 <strong>{detail.turn_count || detail.turns?.length}</strong> 轮</span>
                {detail.total_duration != null && <span>⏱ {formatDuration(detail.total_duration)}</span>}
                {detail.total_tokens != null && detail.total_tokens > 0 && <span>📋 {formatTokens(detail.total_tokens)} tokens</span>}
                {detail.total_cost != null && detail.total_cost > 0 && <span>💰 ${detail.total_cost.toFixed(4)}</span>}
              </div>

              {/* Turn 时间线 */}
              <div style={{ maxHeight: 520, overflowY: "auto", paddingRight: 4 }}>
                {detail.turns!.map((turn, i) => (
                  <TurnBlock key={turn.turn_id || i} turn={turn} index={i} />
                ))}
              </div>
            </>
          )}
        </Card>
      </div>
    </div>
  );
}

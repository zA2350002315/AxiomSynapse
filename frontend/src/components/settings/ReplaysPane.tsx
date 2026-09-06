import { useEffect, useState } from "react";
import { fetchReplayDetail, fetchReplays } from "../../lib/api";
import { toast } from "../../store/ui";
import { Card, Chip, Empty, ErrorState, Skeleton } from "../ui";
import type { ReplayMessage, ReplaySession } from "../../types";

/* ================= 会话回放 =================
   左右分栏：左侧列表（搜索+分页），右侧详情（消息时间线）
   503 处理：replay_manager 未启用时显示提示 */

function formatDate(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function MessageBubble({ msg }: { msg: ReplayMessage }) {
  const isUser = msg.role === "user";
  const isSystem = msg.role === "system";
  const isTool = msg.role === "tool" || msg.role === "tool_call";

  if (isSystem) {
    return (
      <div style={{ textAlign: "center", margin: "6px 0" }}>
        <Chip tone="muted">system: {msg.content.slice(0, 60)}{msg.content.length > 60 ? "…" : ""}</Chip>
      </div>
    );
  }

  if (isTool) {
    return (
      <div style={{ margin: "4px 0", padding: "6px 10px", borderRadius: 6, backgroundColor: "rgba(59,130,246,0.08)", border: "1px solid rgba(59,130,246,0.2)", fontSize: 12 }}>
        <Chip tone="muted">🔧 {msg.role}</Chip>
        <div style={{ marginTop: 4, opacity: 0.8, fontFamily: "monospace", fontSize: 11, wordBreak: "break-all" }}>
          {msg.content.slice(0, 200)}{msg.content.length > 200 ? "…" : ""}
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", justifyContent: isUser ? "flex-end" : "flex-start", margin: "6px 0" }}>
      <div style={{
        maxWidth: "80%",
        padding: "8px 12px",
        borderRadius: 12,
        backgroundColor: isUser ? "var(--accent)" : "var(--bg-secondary)",
        color: isUser ? "#fff" : "inherit",
        fontSize: 13,
        lineHeight: 1.5,
        wordBreak: "break-word",
        whiteSpace: "pre-wrap",
      }}>
        {msg.content}
        {msg.timestamp && (
          <div style={{ fontSize: 10, opacity: 0.4, marginTop: 3, textAlign: isUser ? "right" : "left" }}>
            {formatDate(msg.timestamp)}
          </div>
        )}
      </div>
    </div>
  );
}

export default function ReplaysPane() {
  const [sessions, setSessions] = useState<ReplaySession[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notEnabled, setNotEnabled] = useState(false);
  const [page, setPage] = useState(1);
  const [totalPages, setTotalPages] = useState(1);
  const [total, setTotal] = useState(0);
  const [searchQ, setSearchQ] = useState("");
  const [searchInput, setSearchInput] = useState("");

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ReplaySession | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const loadList = (p = 1, q = "") => {
    setLoading(true);
    setError(null);
    setNotEnabled(false);
    fetchReplays(p, 20, q)
      .then((d) => {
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
      .then((d) => setDetail(d))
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
              请在后端配置中启用会话回放（设置 replay 相关配置），重启服务后重试。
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
              onKeyDown={(e) => e.key === "Enter" && (setSearchQ(searchInput.trim()), loadList(1, searchInput.trim()))}
              style={{ flex: 1, fontSize: 12 }}
            />
            <button className="w-edit" style={{ fontSize: 11, padding: "2px 8px" }} onClick={() => loadList(page, searchQ)}>↻</button>
          </div>

          {sessions.length === 0 ? (
            <Empty icon="📼" text={searchQ ? "无匹配结果，换个关键词试试" : "开始聊天后会话会自动记录到这里"} />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 450, overflowY: "auto" }}>
              {sessions.map((s) => {
                const title = s.title || s.thread_id || "未命名";
                const msgCount = s.message_count || s.messages?.length || 0;
                const isActive = selectedId === s.thread_id;
                return (
                  <div
                    key={s.thread_id || String(s)}
                    onClick={() => loadDetail(s.thread_id)}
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
                    <div style={{ fontSize: 10, opacity: 0.5, marginTop: 2 }}>
                      {formatDate(s.created_at || s.updated_at)} · {msgCount} 条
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
          title={detail ? (detail.title || detail.thread_id || "会话详情") : "会话详情"}
          desc={detail ? `${detail.messages?.length || 0} 条消息 · ${formatDate(detail.created_at)}` : "选择左侧会话查看详情"}
        >
          {detailLoading ? (
            <div style={{ textAlign: "center", padding: 40, opacity: 0.5 }}>加载中…</div>
          ) : !detail ? (
            <Empty icon="👈" text="选择左侧会话查看回放详情" />
          ) : (detail.messages?.length || 0) === 0 ? (
            <Empty icon="💬" text="该会话没有消息记录" />
          ) : (
            <div style={{ maxHeight: 550, overflowY: "auto", padding: "8px 4px" }}>
              {detail.messages!.map((msg, i) => (
                <MessageBubble key={i} msg={msg} />
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

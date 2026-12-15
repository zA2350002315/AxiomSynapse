import { memo, useState } from "react";
import type { ChatMessage } from "../types";
import { useUi } from "../store/ui";
import { useConsole } from "../store/console";
import Markdown from "./Markdown";
import { Clock, Wrench, BookOpen, AlertTriangle, XCircle, Zap, Database, Sparkles } from "../lib/icons";
import { MsgActions } from "./message/MsgActions";
import { ExecutionTimeline } from "./message/ExecutionTimeline";
import { ExecutionGraph } from "./chat/ExecutionGraph";
import { ApprovalCard } from "./message/ApprovalCard";
import { UserContent } from "./message/UserContent";
import { generateFollowups } from "../lib/api";
import { useThrottledValue } from "../hooks/useThrottledValue";

function formatTimeAgo(ts: number): string {
  const diff = Date.now() - ts;
  if (diff < 60000) return "刚刚";
  if (diff < 3600000) return `${Math.floor(diff / 60000)} 分钟前`;
  if (diff < 86400000) return `${Math.floor(diff / 3600000)} 小时前`;
  const d = new Date(ts);
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (d.toDateString() === yesterday.toDateString()) return "昨天 " + d.toTimeString().slice(0, 5);
  if (d.getFullYear() === now.getFullYear()) return `${(d.getMonth() + 1).toString().padStart(2, "0")}-${d.getDate().toString().padStart(2, "0")} ` + d.toTimeString().slice(0, 5);
  return `${d.getFullYear()}-${(d.getMonth() + 1).toString().padStart(2, "0")}-${d.getDate().toString().padStart(2, "0")} ` + d.toTimeString().slice(0, 5);
}

function formatExactTime(ts: number): string {
  const d = new Date(ts);
  return `${d.getFullYear()}-${(d.getMonth() + 1).toString().padStart(2, "0")}-${d.getDate().toString().padStart(2, "0")} ${d.toTimeString().slice(0, 8)}`;
}

/** 流式渲染：生成期间用纯文本（white-space: pre-wrap 保留换行），
 *  避免 ReactMarkdown 每帧全量 reparse（>3000 字时低端机每帧 50-100ms）。
 *  纯文本按约 20fps 更新；消息结束（streaming=false）后由外层切到完整 Markdown。
 *  纯文本光标保留在末尾，给用户"正在打字"的感知。 */
function StreamingMarkdown({ text }: { text: string }) {
  const mdText = useThrottledValue(text, 50, true);
  const hasText = mdText.trim().length > 0;
  return (
    <>
      {hasText && (
        <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{mdText}</div>
      )}
      {/* streaming 时：空文本显示三点跳动，有文本显示呼吸光标 */}
      {hasText ? (
        <span className="s-caret typing-text" />
      ) : (
        <span className="s-caret"><span className="dot" /></span>
      )}
    </>
  );
}

export default memo(function MessageBubble({
  msg,
  index,
  isLast = false,
  highlight = false,
}: {
  msg: ChatMessage;
  index: number;
  isLast?: boolean;
  highlight?: boolean;
}) {
  const openLightbox = useUi((s) => s.openLightbox);
  const editAndResend = useConsole((s) => s.editAndResend);
  const [editing, setEditing] = useState(false);
  const [editText, setEditText] = useState(typeof msg.content === "string" ? msg.content : "");

  if (msg.role === "user") {
    const startEdit = () => {
      setEditText(typeof msg.content === "string" ? msg.content : "");
      setEditing(true);
    };
    const commitEdit = () => {
      const text = editText.trim();
      if (text && text !== (typeof msg.content === "string" ? msg.content : "")) {
        editAndResend(index, text);
      }
      setEditing(false);
    };
    const cancelEdit = () => setEditing(false);

    return (
      <div className={"msg user" + (highlight ? " search-highlight" : "")} data-latest={isLast}>
        <div className="avatar">🐾</div>
        <div className="msg-col">
          <div className={"bubble" + (editing ? " editing" : "")}>
            {editing ? (
              <div className="msg-edit-wrap">
                <textarea
                  className="msg-edit-textarea"
                  value={editText}
                  onChange={(e) => setEditText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                      e.preventDefault();
                      commitEdit();
                    } else if (e.key === "Escape") {
                      e.preventDefault();
                      cancelEdit();
                    }
                  }}
                  autoFocus
                  rows={Math.min(Math.max(editText.split("\n").length, 2), 10)}

                />
                <div className="msg-edit-hint">
                  <span>Ctrl+Enter 发送 · Esc 取消</span>
                  <div className="msg-edit-actions">
                    <button className="msg-edit-btn cancel" onClick={cancelEdit}>取消</button>
                    <button className="msg-edit-btn submit" onClick={commitEdit}>发送</button>
                  </div>
                </div>
              </div>
            ) : (
              <UserContent msg={msg} />
            )}
          </div>
          {!editing && (
            <div className="msg-meta">
              {msg.ts && <span className="msg-time" title={formatExactTime(msg.ts)}>{formatTimeAgo(msg.ts)}</span>}
              <MsgActions msg={msg} index={index} isLast={isLast} isUser onEdit={startEdit} />
            </div>
          )}
        </div>
      </div>
    );
  }

  if (msg.pending) {
    return (
      <div className={"msg bot" + (highlight ? " search-highlight" : "")}>
        <div className="avatar">🌸</div>
        <div className="bubble">
          <ExecutionGraph events={msg.execution_trace} />
          <ApprovalCard messageId={msg.id} approvalId={msg.approval_id} toolCall={msg.tool_call} />
        </div>
      </div>
    );
  }

  const text = typeof msg.content === "string" ? msg.content : "";
  const hasImages = Array.isArray(msg.images) && msg.images.length > 0;
  const hasTools = Array.isArray(msg.tools) && msg.tools.length > 0;
  const programCallTool = hasTools
    ? msg.tools!.find((t) => t.name === "program_call" && t.ok)
    : undefined;
  const reusedProgramId =
    (msg.program?.reused && msg.program.status === "verified" ? msg.program.id : null) ||
    ((programCallTool?.args as Record<string, unknown> | undefined)?.program_id as string | undefined) ||
    null;
  const openPrograms = useUi((s) => s.openPrograms);

  return (
    <div className={"msg bot" + (highlight ? " search-highlight" : "")} data-latest={isLast}>
      <div className="avatar">🌸</div>
      <div className="msg-col">
        <div className="bubble">
          <ExecutionGraph events={msg.execution_trace} streaming={!!msg.streaming} onOpenArtifacts={() => useUi.getState().openArtifacts()} />
          <ExecutionTimeline
            thinking={Array.isArray(msg.thinking) ? msg.thinking : []}
            tools={msg.tools as { name: string; ok?: boolean; dur?: number }[]}
            isLast={isLast}
            streaming={!!msg.streaming}
          />
          {msg.streaming ? (
            <StreamingMarkdown text={text} />
          ) : (
            <Markdown text={text} />
          )}

          {hasImages && (
            <div className="img-gallery">
              {msg.images!.map((src, i) => (
                <img
                  key={i}
                  className="g-img"
                  src={src}
                  alt="生成图"
                  loading="lazy"
                  onClick={() => openLightbox(src)}
                />
              ))}
            </div>
          )}

          {((msg.step_count && !msg.execution_trace?.length) || hasTools || msg.degraded || msg.stopped || msg.total_tokens || msg.cache_hit_rate || msg.duration_s ||
            msg.skills_used?.length || msg.engine_warns?.length || reusedProgramId) && (
            <div className="meta">
              {reusedProgramId ? (
                <button
                  type="button"
                  className="prog-reuse-pill"
                  onClick={openPrograms}
                  title="点击打开程序库查看复用流程与统计"
                >
                  <Zap size={11} />
                  <span>程序复用 · {reusedProgramId}</span>
                  {msg.program?.graduated ? <em>已自动毕业</em> : null}
                </button>
              ) : null}
              {msg.step_count && !msg.execution_trace?.length ? <span><Clock size={11} /> {msg.step_count} 步</span> : null}
              {msg.total_tokens ? <span title="本轮总 token（输入+输出）"><Zap size={11} /> {msg.total_tokens.toLocaleString()} tok</span> : null}
              {msg.cache_hit_rate ? <span title="缓存命中率（本地与 API 同口径）"><Database size={11} /> 缓存 {Math.round(msg.cache_hit_rate * 100)}%</span> : null}
              {msg.duration_s ? <span title="本轮耗时"><Clock size={11} /> {msg.duration_s.toFixed(1)}s</span> : null}
              {hasTools ? <span><Wrench size={11} /> {msg.tools!.length} 次工具</span> : null}
              {msg.skills_used?.length ? <span><BookOpen size={11} /> {msg.skills_used!.join("、")}</span> : null}
              {msg.degraded ? <span title="模型不可用，已切换备用通道"><AlertTriangle size={11} /> 降级</span> : null}
              {msg.stopped ? <span><XCircle size={11} /> 已停止</span> : null}
              {msg.engine_warns?.length ? (
                <span className="meta-warn" title={msg.engine_warns!.join("\n")}>
                  <AlertTriangle size={11} /> {msg.engine_warns!.length} 条运行提示
                </span>
              ) : null}
            </div>
          )}

          {msg.auto_program && !msg.streaming && (
            <div className="prog-learned-bar">
              <Sparkles size={12} />
              <span className="prog-learned-text">
                已自动沉淀可复用程序
                {msg.auto_program.steps ? ` · ${msg.auto_program.steps} 步` : ""}
                {msg.auto_program.params?.length
                  ? ` · 参数：${msg.auto_program.params.slice(0, 4).join(", ")}`
                  : ""}
              </span>
              <button type="button" className="prog-learned-btn" onClick={openPrograms}>
                查看程序库
              </button>
            </div>
          )}
        </div>
        <div className="msg-meta">
          {msg.ts && <span className="msg-time" title={formatExactTime(msg.ts)}>{formatTimeAgo(msg.ts)}</span>}
          <MsgActions msg={msg} index={index} isLast={isLast} isUser={false} />
          {isLast && !msg.streaming && (
            <FollowupQuestions threadId={useConsole.getState().active || ''} context={text} />
          )}
        </div>
      </div>
    </div>
  );
});

function FollowupQuestions({ threadId, context }: { threadId: string; context: string }) {
  const [questions, setQuestions] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [show, setShow] = useState(false);
  const send = useConsole((s) => s.send);

  const generate = async () => {
    setLoading(true);
    setShow(true);
    try {
      const qs = await generateFollowups(threadId, context);
      setQuestions(qs);
    } catch {
      setQuestions([]);
    } finally {
      setLoading(false);
    }
  };

  if (!show) {
    return (
      <button className="followup-toggle" onClick={generate}>
        💡 建议后续问题
      </button>
    );
  }

  return (
    <div className="followup-box">
      <div className="followup-title">
        💡 你可能还想问
        <button className="followup-close" onClick={() => { setShow(false); setQuestions([]); }}>✕</button>
      </div>
      {loading ? (
        <div className="followup-loading">生成中…</div>
      ) : questions.length > 0 ? (
        <div className="followup-list">
          {questions.map((q, i) => (
            <button key={i} className="followup-item" onClick={() => {
              const ta = document.getElementById("msgInput") as HTMLTextAreaElement | null;
              if (ta) { ta.value = ""; ta.dispatchEvent(new Event("input", { bubbles: true })); }
              void send(q);
              setShow(false); setQuestions([]);
            }}>
              {q}
            </button>
          ))}
        </div>
      ) : (
        <div className="followup-empty">暂无建议</div>
      )}
    </div>
  );
}

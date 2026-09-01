import { useState } from "react";
import type { A2aDelegation, A2aTranscriptMsg, ChatMessage, MsgContent } from "../types";
import { useConsole } from "../store/console";
import { toast } from "../store/ui";
import { useUi } from "../store/ui";
import { ATTACH_ICON } from "../lib/toolIcon";
import { prettyJson } from "../lib/format";
import Markdown from "./Markdown";

/* 提取消息纯文本（复制用）：user 的附件分段只取文字部分 */
function msgText(m: ChatMessage): string {
  if (typeof m.content === "string") return m.content;
  return (m.content ?? [])
    .filter((p) => p.type === "text")
    .map((p) => (p as { type: "text"; text: string }).text)
    .join("\n");
}

/* 剪贴板写入：10.10.x 等非安全上下文没有 navigator.clipboard，走 execCommand 降级 */
async function copyText(t: string) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(t);
    } else {
      const ta = document.createElement("textarea");
      ta.value = t;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    toast("已复制");
  } catch {
    toast("复制失败");
  }
}

/* 消息操作条：复制 / 点赞 / 点踩 / 重新生成（悬停显现，有反馈时常驻） */
function MsgActions({
  msg,
  index,
  isLast,
  isUser,
}: {
  msg: ChatMessage;
  index: number;
  isLast: boolean;
  isUser: boolean;
}) {
  const setFeedback = useConsole((s) => s.setFeedback);
  const regenerate = useConsole((s) => s.regenerate);
  if (msg.streaming || msg.pending) return null;

  const canRegen = !isUser && isLast && !msg.waiting;
  const showRegen = !isUser && isLast;
  const hasFb = msg.fb === "up" || msg.fb === "down";

  return (
    <div className={"msg-acts" + (hasFb ? " stay" : "")}>
      <button
        className="act-btn"
        title="复制"
        onClick={() => void copyText(msgText(msg))}
      >
        ⧉ 复制
      </button>
      {!isUser && (
        <>
          <button
            className={"act-btn" + (msg.fb === "up" ? " on-up" : "")}
            title="点赞"
            onClick={() => setFeedback(index, "up")}
          >
            👍{msg.fb === "up" ? " 已赞" : ""}
          </button>
          <button
            className={"act-btn" + (msg.fb === "down" ? " on-down" : "")}
            title="点踩"
            onClick={() => setFeedback(index, "down")}
          >
            👎{msg.fb === "down" ? " 已踩" : ""}
          </button>
        </>
      )}
      {showRegen && (
        <button
          className={"act-btn" + (canRegen ? "" : " dim")}
          title={canRegen ? "基于原上下文重新生成" : "仅最后一条回复可重新生成"}
          onClick={() => canRegen && void regenerate()}
        >
          ↻ 重新生成
        </button>
      )}
    </div>
  );
}

/* 单条转录消息的精简渲染（对方 Agent 会话流） */
function Truncated({ text, max = 600 }: { text: string; max?: number }) {
  const [open, setOpen] = useState(false);
  if (text.length <= max) return <div className="dlg-line">{text}</div>;
  return (
    <div className="dlg-line">
      {open ? text : text.slice(0, max) + "…"}
      <button className="dlg-more" onClick={() => setOpen(!open)}>
        {open ? "收起" : "展开全文"}
      </button>
    </div>
  );
}

function TrMsg({ m }: { m: A2aTranscriptMsg }) {
  const role = m.role;
  if (role === "user") {
    const c = typeof m.content === "string" ? m.content : prettyJson(m.content ?? {});
    return (
      <div className="dlg-msg dlg-user">
        <span className="dlg-role">📨 委派任务</span>
        <Truncated text={c} />
      </div>
    );
  }
  if (role === "tool") {
    const c = typeof m.content === "string" ? m.content : prettyJson(m.content ?? {});
    return (
      <div className="dlg-msg dlg-tool">
        <span className="dlg-role">↩️ 工具 {m.name ?? ""}</span>
        <Truncated text={c} />
      </div>
    );
  }
  // assistant
  const c = typeof m.content === "string" ? m.content : "";
  return (
    <div className="dlg-msg dlg-assistant">
      <span className="dlg-role">🤖 对方</span>
      {c ? <Truncated text={c} /> : null}
      {Array.isArray(m.tool_calls) && m.tool_calls.length > 0 && (
        <div className="dlg-tools">
          {m.tool_calls.map((tc, i) => (
            <div className="dlg-toolcall" key={i}>
              🔧 调用 {tc.name ?? "?"}
              {tc.args != null && <pre className="dlg-args">{prettyJson(tc.args)}</pre>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/* 一次 A2A 委派转录的可折叠展开块 */
function A2aDelegationBlock({ dlg }: { dlg: A2aDelegation }) {
  const [open, setOpen] = useState(false);
  const n = dlg.transcript?.length ?? 0;
  return (
    <div className="a2a-dlg">
      <button className="a2a-dlg-toggle" onClick={() => setOpen(!open)}>
        🤝 远程协作对话 · {dlg.peer}（{n} 条）
        <span className="a2a-dlg-caret">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="a2a-dlg-body">
          {dlg.task ? (
            <div className="dlg-msg dlg-task">
              <span className="dlg-role">📋 委派指令</span>
              <div className="dlg-line">{dlg.task}</div>
            </div>
          ) : null}
          {(dlg.transcript ?? []).map((m, i) => (
            <TrMsg key={i} m={m} />
          ))}
        </div>
      )}
    </div>
  );
}

/* ================= 单条消息气泡 =================
   user：纯文本或 [text, attachment...] 数组；
   bot：流式占位（caret）/ 普通 Markdown / 待审批卡 / 生图画廊 / meta 行。 */

function UserContent({ content }: { content: MsgContent }) {
  if (typeof content === "string") {
    return <div className="s-text">{content}</div>;
  }
  return (
    <>
      {content.map((p, i) =>
        p.type === "text" ? (
          <div className="s-text" key={i}>
            {p.text}
          </div>
        ) : (
          <span className="att-msg" key={i}>
            {ATTACH_ICON[p.file.kind] || "📎"} {p.file.name}
          </span>
        ),
      )}
    </>
  );
}

/* 深度思考折叠块：展示推理模型的 reasoning 过程（可展开/收起） */
function ThinkingBlock({ lines }: { lines: string[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="think-wrap">
      <button className="think-toggle" onClick={() => setOpen(!open)}>
        💭 {open ? "收起思考" : `深度思考（${lines.length} 段）`}
      </button>
      {open && (
        <div className="think-body">
          {lines.map((t, i) => (
            <div key={i} className="think-seg">
              <span className="think-tag">请求 {i + 1}</span>
              <div className="think-line">{t}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function ApprovalCard({ toolCall }: { toolCall?: Record<string, unknown> }) {
  const resume = useConsole((s) => s.resume);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState(false);

  const send = async (decision: "approve" | "reject") => {
    if (pending) return;
    setPending(true);
    await resume(decision, note);
  };

  return (
    <div className="approval">
      <div className="ap-title">
        <span className="ic">⚠</span> 需要你的批准
      </div>
      <pre className="ap-tool">{prettyJson(toolCall ?? {})}</pre>
      <textarea
        className="ap-note"
        placeholder="附言（可选）：给 Agent 的补充说明"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
      <div className="ap-btns">
        <button className="ap-no" onClick={() => send("reject")} disabled={pending}>
          拒绝
        </button>
        <button className="ap-ok" onClick={() => send("approve")} disabled={pending}>
          {pending ? "处理中…" : "批准"}
        </button>
      </div>
    </div>
  );
}

export default function MessageBubble({
  msg,
  index,
  isLast = false,
}: {
  msg: ChatMessage;
  index: number;
  isLast?: boolean;
}) {
  const openLightbox = useUi((s) => s.openLightbox);

  if (msg.role === "user") {
    return (
      <div className="msg user">
        <div className="avatar">🐾</div>
        <div className="msg-col">
          <div className="bubble">
            <UserContent content={msg.content ?? ""} />
          </div>
          <MsgActions msg={msg} index={index} isLast={isLast} isUser />
        </div>
      </div>
    );
  }

  /* ---- bot ---- */
  if (msg.pending) {
    return (
      <div className="msg bot">
        <div className="avatar">🌸</div>
        <div className="bubble">
          <ApprovalCard toolCall={msg.tool_call as Record<string, unknown>} />
        </div>
      </div>
    );
  }

  const text = typeof msg.content === "string" ? msg.content : "";
  const hasImages = Array.isArray(msg.images) && msg.images.length > 0;
  const hasTools = Array.isArray(msg.tools) && msg.tools.length > 0;
  const hasDelegations = Array.isArray(msg.a2a_delegations) && msg.a2a_delegations.length > 0;

  return (
    <div className="msg bot">
      <div className="avatar">🌸</div>
      <div className="msg-col">
        <div className="bubble">
          {Array.isArray(msg.thinking) && msg.thinking.length > 0 && (
            <ThinkingBlock lines={msg.thinking} />
          )}
          {msg.streaming ? (
            <>
              <Markdown text={text} />
              <span className="s-caret" />
            </>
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

          {(msg.step_count || hasTools || msg.memories_used || msg.degraded || msg.stopped ||
            msg.skills_used?.length || msg.rules_count || msg.engine_warns?.length || msg.credit_note) && (
            <div className="meta">
              {msg.step_count ? <span>⏱ {msg.step_count} 步</span> : null}
              {hasTools ? <span>🔧 {msg.tools!.length} 次工具</span> : null}
              {msg.memories_used ? <span>🧠 记忆 {msg.memories_used}</span> : null}
              {msg.skills_used?.length ? <span>📖 技能 {msg.skills_used!.join("、")}</span> : null}
              {msg.rules_count ? <span>🧭 规则 {msg.rules_count}</span> : null}
              {msg.degraded ? <span>⚠️ 降级</span> : null}
              {msg.stopped ? <span>🛑 已停止</span> : null}
              {msg.engine_warns?.length ? (
                <span className="meta-warn" title={msg.engine_warns!.join("\n")}>
                  ⚡ 引擎提醒 {msg.engine_warns!.length}
                </span>
              ) : null}
              {msg.credit_note ? (
                <span className="meta-credit" title="本次任务失败后的信用归因（已降权相关路径/沉淀教训）">
                  🧬 {msg.credit_note}
                </span>
              ) : null}
            </div>
          )}

          {hasDelegations && (
            <div className="a2a-dlgs">
              {msg.a2a_delegations!.map((d) => (
                <A2aDelegationBlock key={d.id} dlg={d} />
              ))}
            </div>
          )}
        </div>
        <MsgActions msg={msg} index={index} isLast={isLast} isUser={false} />
      </div>
    </div>
  );
}

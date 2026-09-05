import { memo, useEffect, useRef, useState } from "react";
import type { A2aDelegation, A2aTranscriptMsg, ChatMessage, MsgContent, PlanStep } from "../types";
import { useConsole } from "../store/console";
import { useTrace } from "../store/trace";
import { toast } from "../store/ui";
import { useUi } from "../store/ui";
import { ATTACH_ICON } from "../lib/toolIcon";
import { prettyJson } from "../lib/format";
import Markdown from "./Markdown";
import { Button } from "./ui";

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

/* 细线 SVG 图标（Lucide 风格，跟随 currentColor） */
function ActIcon({ name }: { name: "copy" | "up" | "down" | "regen" }) {
  const paths: Record<string, React.ReactNode> = {
    copy: (
      <>
        <rect x="9" y="9" width="13" height="13" rx="2.5" ry="2.5" />
        <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
      </>
    ),
    up: (
      <path d="M7 10v12M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" />
    ),
    down: (
      <path d="M17 14V2M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" />
    ),
    regen: (
      <>
        <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
        <path d="M3 3v5h5" />
      </>
    ),
  };
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      {paths[name]}
    </svg>
  );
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
        <ActIcon name="copy" /> 复制
      </button>
      {!isUser && (
        <>
          <button
            className={"act-btn" + (msg.fb === "up" ? " on-up" : "")}
            title="点赞"
            onClick={() => setFeedback(index, "up")}
          >
            <ActIcon name="up" /> {msg.fb === "up" ? "已赞" : "赞"}
          </button>
          <button
            className={"act-btn" + (msg.fb === "down" ? " on-down" : "")}
            title="点踩"
            onClick={() => setFeedback(index, "down")}
          >
            <ActIcon name="down" /> {msg.fb === "down" ? "已踩" : "踩"}
          </button>
        </>
      )}
      {showRegen && (
        <button
          className={"act-btn" + (canRegen ? "" : " dim")}
          title={canRegen ? "基于原上下文重新生成" : "仅最后一条回复可重新生成"}
          onClick={() => canRegen && void regenerate()}
        >
          <ActIcon name="regen" /> 重新生成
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
function ThinkingBlock({
  lines,
  tools,
  streaming,
}: {
  lines: string[];
  tools?: { name: string; ok: boolean; dur?: number }[];
  /** 实时思考中：首段内容从空长出时自动展开一次（看到字逐帧冒出），
      之后用户手动收起不再打扰；历史消息/非流式不受影响 */
  streaming?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const autoOpened = useRef(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (streaming && !autoOpened.current && lines.length > 0) {
      autoOpened.current = true;
      setOpen(true);
    }
  }, [streaming, lines.length]);
  // 实时跟随：思考逐字增长时贴底滚动（streaming 期间打开即保持看最新字；
  // 结束后停止，用户可自由回看历史段）
  useEffect(() => {
    if (open && streaming && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [open, streaming, lines]);
  /* 有思考段 → 深度思考；没有（非推理模型）但有工具调用 → 执行步骤兜底。
     两者都没有则不渲染——保证"💭/🔧 折叠条"出现即有内容。 */
  if (lines.length === 0 && (!tools || tools.length === 0)) return null;
  const isThought = lines.length > 0;
  return (
    <div className="think-wrap">
      <button className="think-toggle" onClick={() => setOpen(!open)}>
        {isThought
          ? `💭 ${open ? "收起思考" : `深度思考（${lines.length} 段）`}`
          : `🔧 ${open ? "收起步骤" : `执行步骤（${tools!.length} 步）`}`}
      </button>
      {open && (
        <div className="think-body" ref={bodyRef}>
          {isThought
            ? lines.map((t, i) => (
                <div key={i} className="think-seg">
                  <span className="think-tag">请求 {i + 1}</span>
                  <div className="think-line">{t}</div>
                </div>
              ))
            : tools!.map((t, i) => (
                <div key={i} className="think-seg">
                  <span className="think-tag">
                    {t.ok ? "✓" : "✕"} {i + 1}
                  </span>
                  <div className="think-line">
                    <b>{t.name}</b>
                    {t.dur !== undefined && ` · ${t.dur < 1000 ? `${t.dur}ms` : `${(t.dur / 1000).toFixed(1)}s`}`}
                  </div>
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
        <Button variant="danger" onClick={() => send("reject")} disabled={pending}>
          拒绝
        </Button>
        <Button variant="primary" onClick={() => send("approve")} disabled={pending} loading={pending}>
          {pending ? "处理中…" : "批准"}
        </Button>
      </div>
    </div>
  );
}

/* 引擎活动 chip（T4）：流式期间显示引擎此刻在干什么——消费 trace 事件流的最后一拍。
   node_start → 进行时态（思考中/执行工具中/等待审批）；node_end 带工具 → 一拍完成
   回执（✓ 工具名 · 耗时）。数据经 SSE 实时推送（trace store），气泡不再"静默忙碌"。 */
function ActivityChip() {
  const last = useTrace((s) => s.events[s.events.length - 1]);
  if (!last) return null;
  let icon = "⚙️";
  let text = "";
  if (last.event === "node_start") {
    const n = last.node || "";
    if (n.includes("llm") || n.includes("planner")) { icon = "🤔"; text = "思考中…"; }
    else if (n.includes("tool")) { icon = "🔧"; text = "执行工具中…"; }
    else if (n.includes("approval")) { icon = "⚠️"; text = "等待审批"; }
    else if (n.includes("verify")) { icon = "🔍"; text = "验证产出…"; }
    else { icon = "⚙️"; text = n ? `执行 ${n}…` : "工作中…"; }
  } else if (last.event === "node_end" && last.tool) {
    icon = last.tool.ok === false ? "✕" : "✓";
    const dur = last.duration_ms;
    text = `${last.tool.name}${dur ? ` · ${dur < 1000 ? `${Math.round(dur)}ms` : `${(dur / 1000).toFixed(1)}s`}` : ""}`;
  } else {
    return null;
  }
  return (
    <div className="act-chip" role="status">
      <span aria-hidden>{icon}</span> {text}
    </div>
  );
}

/* 执行计划卡片（T5）：planner 产物 + 完成勾——计划从"引擎内部状态"变成用户可见的进度 */
function PlanCard({ plan }: { plan: PlanStep[] }) {
  if (!plan.length) return null;
  const done = plan.filter((p) => p.done).length;
  return (
    <div className="plan-card">
      <div className="plan-head">📋 执行计划（{done}/{plan.length} 完成）</div>
      {plan.map((p, i) => (
        <div className={"plan-step" + (p.done ? " ok" : "")} key={i}>
          <span className="plan-tick">{p.done ? "✓" : "○"}</span>
          <span>
            {p.goal}
            {p.expect_tools?.length ? <em className="plan-tools"> · {p.expect_tools.join(", ")}</em> : null}
          </span>
        </div>
      ))}
    </div>
  );
}

export default memo(function MessageBubble({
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
          <PlanCard plan={Array.isArray(msg.plan) ? msg.plan : []} />
          <ThinkingBlock
            lines={Array.isArray(msg.thinking) ? msg.thinking : []}
            tools={msg.tools as { name: string; ok: boolean; dur?: number }[] | undefined}
            streaming={!!msg.streaming}
          />
          {msg.streaming ? (
            <>
              <Markdown text={text} />
              <span className="s-caret" />
              <ActivityChip />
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

          {(msg.step_count || hasTools || msg.degraded || msg.stopped ||
            msg.skills_used?.length || msg.engine_warns?.length) && (
            <div className="meta">
              {msg.step_count ? <span>⏱ {msg.step_count} 步</span> : null}
              {hasTools ? <span>🔧 {msg.tools!.length} 次工具</span> : null}
              {msg.skills_used?.length ? <span>📖 {msg.skills_used!.join("、")}</span> : null}
              {msg.degraded ? <span title="模型不可用，已切换备用通道">⚠️ 降级</span> : null}
              {msg.stopped ? <span>🛑 已停止</span> : null}
              {msg.engine_warns?.length ? (
                <span className="meta-warn" title={msg.engine_warns!.join("\n")}>
                  ⚠️ {msg.engine_warns!.length} 条运行提示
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
});

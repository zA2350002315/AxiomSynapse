import { useEffect, useRef } from "react";
import { useConsole } from "../store/console";
import { useUi, askConfirm } from "../store/ui";
import MessageBubble from "./MessageBubble";
import InputArea from "./InputArea";
import { XiaoE, useXiaoEState, XIAOE_STATE_LABEL } from "./XiaoE";
/* ================= 中间聊天区 =================
   顶栏（小E 状态 + 会话标题 + 当前模型 + 清空）、消息流（自动滚到底）、底部输入区。 */
export default function ChatArea() {
  const active = useConsole((s) => s.active);
  const sessions = useConsole((s) => s.sessions);
  const clearThread = useConsole((s) => s.clearThread);
  const openSettings = useUi((s) => s.openSettings);
  const toggleSb = useUi((s) => s.toggleSb);
  const xeState = useXiaoEState();

  const session = active ? sessions[active] : null;
  const msgs = session?.messages ?? [];
  const msgAreaRef = useRef<HTMLDivElement>(null);
  const stateLabel =
    xeState === "idle" || xeState === "error"
      ? XIAOE_STATE_LABEL[xeState]
      : XIAOE_STATE_LABEL[xeState] + "…";

  useEffect(() => {
    const el = msgAreaRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [msgs.length, active]);

  const onClear = () => {
    if (!msgs.length) return;
    askConfirm("确定清空当前会话的全部消息吗？", () => clearThread());
  };

  return (
    <section id="chat" className="panel">
      <div className="chat-top">
        <div className="chat-title">
          <button className="btn-ghost btn-menu" onClick={toggleSb} title="会话列表" aria-label="会话列表">
            ☰
          </button>
          <XiaoE state={xeState} size={48} />
          <div className="chat-title-txt">
            <div className="chat-title-name">{session?.title || "新会话"}</div>
            <div className={"xe-state-label" + (xeState === "error" ? " err" : "")}>{stateLabel}</div>
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="btn-ghost btn-sq" style={{ width: "auto", padding: "6px 14px" }} onClick={openSettings} title="模型/设置">
            ⚙<span className="btn-label"> 模型/设置</span>
          </button>
          <button
            className="btn-ghost btn-sq"
            style={{ width: "auto", padding: "6px 14px" }}
            onClick={onClear}
            disabled={!msgs.length}
            title="清空"
          >
            🗑<span className="btn-label"> 清空</span>
          </button>
        </div>
      </div>

      <div id="msgArea" ref={msgAreaRef}>
        {msgs.length === 0 && (
          <div className="tp-empty" style={{ textAlign: "center", padding: "40px 10px", color: "var(--txt3)" }}>
            还没有消息，发条消息开始对话吧 ✨
          </div>
        )}
        {msgs.map((m, i) => (
          <MessageBubble key={i} msg={m} />
        ))}
      </div>

      <InputArea />
    </section>
  );
}

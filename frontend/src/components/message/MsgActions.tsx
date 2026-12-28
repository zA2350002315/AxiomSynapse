import { useConsole } from "../../store/console";
import { toast, askConfirm, useUi } from "../../store/ui";
import { Copy, ThumbsUp, ThumbsDown, RotateCcw, Trash2, Pencil } from "../../lib/icons";
import { GitFork } from "lucide-react";
import type { ChatMessage } from "../../types";

function msgText(m: ChatMessage): string {
  if (typeof m.content === "string") return m.content;
  return (m.content ?? [])
    .filter((p) => p.type === "text")
    .map((p) => (p as { type: "text"; text: string }).text)
    .join("\n");
}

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

/** Codex-style quiet icon-only action strip (revealed cleanly on hover or on the latest message) */
export function MsgActions({
  msg,
  index,
  isLast,
  isUser,
  onEdit,
}: {
  msg: ChatMessage;
  index: number;
  isLast: boolean;
  isUser: boolean;
  onEdit?: () => void;
}) {
  const setFeedback = useConsole((s) => s.setFeedback);
  const regenerate = useConsole((s) => s.regenerate);
  const deleteMessage = useConsole((s) => s.deleteMessage);
  if (msg.streaming || msg.pending) return null;

  const canRegen = !isUser && isLast && !msg.waiting;
  const showRegen = !isUser && isLast;
  const hasFb = msg.fb === "up" || msg.fb === "down";

  return (
    <div className={"codex-msg-acts" + (hasFb || isLast ? " stay" : "")}>
      <button type="button" className="codex-act-ic" onClick={() => void copyText(msgText(msg))} title="复制" aria-label="复制">
        <Copy size={13} />
      </button>
      {isUser && onEdit && (
        <button type="button" className="codex-act-ic" onClick={onEdit} title="编辑并重发" aria-label="编辑并重发">
          <Pencil size={13} />
        </button>
      )}
      {!isUser && (
        <>
          <button
            type="button"
            className={"codex-act-ic" + (msg.fb === "up" ? " on-up" : "")}
            onClick={() => setFeedback(index, "up")}
            title={msg.fb === "up" ? "已赞" : "点赞"}
            aria-label="点赞"
          >
            <ThumbsUp size={13} />
          </button>
          <button
            type="button"
            className={"codex-act-ic" + (msg.fb === "down" ? " on-down" : "")}
            onClick={() => setFeedback(index, "down")}
            title={msg.fb === "down" ? "已踩" : "点踩"}
            aria-label="点踩"
          >
            <ThumbsDown size={13} />
          </button>
        </>
      )}
      {!isUser && (
        <button
          type="button"
          className="codex-act-ic"
          onClick={() => useUi.getState().openOrFocusDockTab("fork-lab")}
          title="双时间线分叉对比（Fork Lab）"
          aria-label="双时间线分叉对比"
        >
          <GitFork size={13} />
        </button>
      )}
      {showRegen && (
        <button
          type="button"
          className="codex-act-ic"
          onClick={() => canRegen && void regenerate()}
          disabled={!canRegen}
          title={canRegen ? "重新生成" : "仅最后一条回复可重新生成"}
          aria-label="重新生成"
        >
          <RotateCcw size={13} />
        </button>
      )}
      <button
        type="button"
        className="codex-act-ic danger"
        onClick={() => askConfirm(isUser ? "删除这条消息及其回复？" : "删除这条消息？", () => deleteMessage(index))}
        title="删除"
        aria-label="删除"
      >
        <Trash2 size={13} />
      </button>
    </div>
  );
}

import { useConsole } from "../../store/console";
import { toast, askConfirm } from "../../store/ui";
import { Button } from "../ui";
import { Copy, ThumbsUp, ThumbsDown, RotateCcw, Trash2, Pencil } from "../../lib/icons";
import type { ChatMessage } from "../../types";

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
    <div className={"msg-acts" + (hasFb ? " stay" : "")}>
      <Button variant="ghost" size="sm" icon={<Copy />} onClick={() => void copyText(msgText(msg))} title="复制">复制</Button>
      {isUser && onEdit && (
        <Button variant="ghost" size="sm" icon={<Pencil />} onClick={onEdit} title="编辑后重新发送">编辑</Button>
      )}
      {!isUser && (
        <>
          <Button variant="ghost" size="sm" icon={<ThumbsUp />}
            onClick={() => setFeedback(index, "up")} title="点赞"
            className={msg.fb === "up" ? "act-on-up" : ""}>
            {msg.fb === "up" ? "已赞" : "赞"}
          </Button>
          <Button variant="ghost" size="sm" icon={<ThumbsDown />}
            onClick={() => setFeedback(index, "down")} title="点踩"
            className={msg.fb === "down" ? "act-on-down" : ""}>
            {msg.fb === "down" ? "已踩" : "踩"}
          </Button>
        </>
      )}
      {showRegen && (
        <Button variant="ghost" size="sm" icon={<RotateCcw />}
          onClick={() => canRegen && void regenerate()}
          disabled={!canRegen}
          title={canRegen ? "基于原上下文重新生成" : "仅最后一条回复可重新生成"}>
          重新生成
        </Button>
      )}
      <Button variant="ghost" size="sm" icon={<Trash2 />}
        onClick={() => askConfirm(isUser ? "删除这条消息及其回复？" : "删除这条消息？", () => deleteMessage(index))}
        title="删除消息">
        删除
      </Button>
    </div>
  );
}

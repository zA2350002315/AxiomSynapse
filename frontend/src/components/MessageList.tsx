import { memo } from "react";
import type { ChatMessage } from "../types";
import MessageBubble from "./MessageBubble";
import { EmptyState } from "./chat/EmptyState";
import type { XiaoEState } from "./XiaoE";

interface MessageListProps {
  msgs: ChatMessage[];
  hiddenCount: number;
  totalCount: number;
  xeState: XiaoEState;
  onLoadEarlier: () => void;
  matchIndices?: number[];
  currentMatchIdx?: number;
}

/**
 * 消息列表独立组件（memo 包裹）。
 * 抽离目的：ChatArea 订阅 traceEvents，trace 变化会触发 ChatArea 重渲染，
 * 但消息列表不应因此重渲染——memo 浅比较 props，msgs 引用不变则跳过。
 * 流式输出时只有最后一条消息变化（patchLast 创建新数组），
 * 前面的消息因 MessageBubble memo + 引用稳定而完全不重渲染。
 */
export const MessageList = memo(function MessageList({
  msgs,
  hiddenCount,
  totalCount,
  xeState,
  onLoadEarlier,
  matchIndices,
  currentMatchIdx,
}: MessageListProps) {
  const isMatch = (realIndex: number) => matchIndices?.includes(realIndex) ?? false;
  const isCurrentMatch = (realIndex: number) => currentMatchIdx === realIndex;

  return (
    <>
      {totalCount === 0 && <EmptyState xeState={xeState} />}
      {hiddenCount > 0 && (
        <button className="load-earlier" onClick={onLoadEarlier}>
          加载更早的消息（还有 {hiddenCount} 条）
        </button>
      )}
      {msgs.map((m, i) => {
        const realIndex = hiddenCount + i;
        const match = isMatch(realIndex);
        const current = isCurrentMatch(realIndex);
        return (
          <div
            key={m.id || realIndex}
            id={"msg-" + realIndex}
            className={
              "msg-wrapper" +
              (match ? " msg-match" : "") +
              (current ? " msg-match-current" : "")
            }
          >
            <MessageBubble
              msg={m}
              index={realIndex}
              isLast={realIndex === totalCount - 1}
            />
          </div>
        );
      })}
    </>
  );
});

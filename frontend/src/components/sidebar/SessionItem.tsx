import { memo, useState, type KeyboardEvent } from "react";
import { sessionCost } from "../../lib/costStore";
import { Pin, PinOff, Pencil, Trash2, Radio, Tag, ICON_SIZE_SM } from "../../lib/icons";
import { SESSION_TAGS, getTag } from "../../lib/tags";
import type { ChatMessage, Session } from "../../types";

function lastAssistant(s: Session): ChatMessage | undefined {
  for (let i = s.messages.length - 1; i >= 0; i--) {
    if (s.messages[i].role === "assistant") return s.messages[i];
  }
  return undefined;
}

type TaskStatus = "running" | "stopped" | "done" | "idle";

function statusOf(s: Session): TaskStatus {
  const m = lastAssistant(s);
  if (!m) return s.messages.length ? "done" : "idle";
  // 刷新页面后不再显示"执行中"，只判断是否已停止
  if (typeof m.content === "string" && m.content.trim().startsWith("⏹")) return "stopped";
  return "done";
}

const STATUS_LABEL: Record<TaskStatus, string> = {
  running: "执行中",
  stopped: "已停止",
  done: "完成",
  idle: "待开始",
};

function fmtCost(c: number): string {
  if (c <= 0) return "¥0";
  return "¥" + (c < 1 ? c.toFixed(3) : c.toFixed(2));
}

/* 单个任务（会话）项：标题 + 时间/模型副行，右侧状态胶囊；保留重命名/置顶/删除/标签 */
function SessionItem({
  id,
  session,
  active,
  selectMode,
  selected,
  renaming,
  editText,
  modelLabel,
  model,
  onSelect,
  onSwitch,
  onStartRename,
  onCommitRename,
  onEditTextChange,
  onCancelRename,
  onTogglePin,
  onDelete,
  onSetTag,
}: {
  id: string;
  session: Session;
  active: boolean;
  selectMode: boolean;
  selected: boolean;
  renaming: boolean;
  editText: string;
  modelLabel: string;
  model: string;
  onSelect: () => void;
  onSwitch: () => void;
  onStartRename: (id: string, title: string) => void;
  onCommitRename: () => void;
  onEditTextChange: (text: string) => void;
  onCancelRename: () => void;
  onTogglePin: (id: string) => void;
  onDelete: (id: string, title: string) => void;
  onSetTag: (id: string, tag: string | null) => void;
}) {
  const title = session.title || "新会话";
  const [tagPickerOpen, setTagPickerOpen] = useState(false);
  const tag = getTag(session.tag);
  const status = statusOf(session);
  const cost = sessionCost(id);

  const handleKeyDown = (e: KeyboardEvent) => {
    if (e.target !== e.currentTarget) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      selectMode ? onSelect() : onSwitch();
    }
  };

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={selectMode ? `选择会话: ${title}` : `切换到会话: ${title}`}
      className={
        "session" + (active ? " active" : "") + (selectMode && selected ? " sel" : "")
      }
      onClick={() => (selectMode ? onSelect() : onSwitch())}
      onKeyDown={handleKeyDown}
    >
      {selectMode ? (
        <span className={"s-check" + (selected ? " on" : "")}>{selected ? "✓" : ""}</span>
      ) : (
        <span className={"s-dot" + (tag ? " tagged" : "")} style={tag ? { background: tag.color } : undefined} />
      )}
      <div className="s-body">
        <div className="s-row1">
          {renaming ? (
            <input
              className="s-rename"
              autoFocus
              value={editText}
              onChange={(e) => onEditTextChange(e.target.value)}
              onBlur={onCommitRename}
              onKeyDown={(e) => {
                e.stopPropagation();
                if (e.key === "Enter") onCommitRename();
                else if (e.key === "Escape") {
                  e.preventDefault();
                  onCancelRename();
                }
              }}
              onClick={(e) => e.stopPropagation()}
            />
          ) : (
            <>
              <span className="s-name" title={title} onDoubleClick={() => onStartRename(id, title)}>
                {id.startsWith("a2a-") && (
                  <span className="s-badge" title="A2A 入站会话（别的智能体发来）"><Radio size={ICON_SIZE_SM} /></span>
                )}
                {title}
              </span>
              {!selectMode && (
                <>
                  <div className="s-tag-wrap">
                    <button
                      className={"s-tag-btn" + (tag ? " on" : "")}
                      title="设置标签"
                      style={tag ? { color: tag.color } : undefined}
                      onClick={(e) => { e.stopPropagation(); setTagPickerOpen(!tagPickerOpen); }}
                    >
                      <Tag size={ICON_SIZE_SM} />
                    </button>
                    {tagPickerOpen && (
                      <div className="s-tag-picker" onClick={(e) => e.stopPropagation()}>
                        <div className="s-tag-picker-title">选择标签</div>
                        <div className="s-tag-picker-list">
                          {SESSION_TAGS.map((t) => (
                            <button
                              key={t.key}
                              className={"s-tag-option" + (session.tag === t.key ? " active" : "")}
                              onClick={() => { onSetTag(id, session.tag === t.key ? null : t.key); setTagPickerOpen(false); }}
                            >
                              <span className="s-tag-dot" style={{ background: t.color }} />
                              {t.label}
                            </button>
                          ))}
                        </div>
                        {session.tag && (
                          <button className="s-tag-clear" onClick={() => { onSetTag(id, null); setTagPickerOpen(false); }}>
                            清除标签
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                  <button
                    className={"s-pin-btn" + (session.pinned ? " on" : "")}
                    title={session.pinned ? "取消置顶" : "置顶"}
                    onClick={(e) => { e.stopPropagation(); onTogglePin(id); }}
                  >
                    {session.pinned ? <Pin size={ICON_SIZE_SM} /> : <PinOff size={ICON_SIZE_SM} />}
                  </button>
                  <button
                    className="s-ren-btn"
                    title="重命名"
                    onClick={(e) => { e.stopPropagation(); onStartRename(id, title); }}
                  >
                    <Pencil size={ICON_SIZE_SM} />
                  </button>
                  <button
                    className="s-del"
                    title="删除会话"
                    onClick={(e) => { e.stopPropagation(); onDelete(id, title); }}
                  >
                    <Trash2 size={ICON_SIZE_SM} />
                  </button>
                </>
              )}
            </>
          )}
        </div>
        {!renaming && (
          <div className="s-meta">
            {session.messages.length > 0 && <span>{session.messages.length} 条</span>}
            {cost > 0 && <span className="s-cost">{fmtCost(cost)}</span>}
            <span className="s-model" title="当前模型">{modelLabel || model}</span>
            {status !== "idle" && (
              <span className={"task-pill " + status}>{STATUS_LABEL[status]}</span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export const SessionItemMemo = memo(SessionItem);

import { memo, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { sessionCost } from "../../lib/costStore";
import { MoreHorizontal, Pin, PinOff, Pencil, Trash2, Radio, ICON_SIZE_SM } from "../../lib/icons";
import { SESSION_TAGS, getTag } from "../../lib/tags";
import type { ChatMessage, Session } from "../../types";

function lastAssistant(s: Session): ChatMessage | undefined {
  for (let i = s.messages.length - 1; i >= 0; i--) {
    if (s.messages[i].role === "assistant") return s.messages[i];
  }
  return undefined;
}

type TaskStatus = "running" | "stopped" | "done" | "idle";

function statusOf(s: Session, busy = false): TaskStatus {
  if (busy) return "running";
  const m = lastAssistant(s);
  if (!m) return s.messages.length ? "done" : "idle";
  if (m.streaming) return "running";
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
  busy = false,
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
  busy?: boolean;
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
  const [menuOpen, setMenuOpen] = useState(false);
  const menuWrapRef = useRef<HTMLDivElement>(null);
  const tag = getTag(session.tag);
  const status = statusOf(session, busy);
  const cost = sessionCost(id);

  useEffect(() => {
    if (!menuOpen) return;
    const onOutside = (e: PointerEvent) => {
      if (menuWrapRef.current && !menuWrapRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setMenuOpen(false);
      }
    };
    document.addEventListener("pointerdown", onOutside, true);
    window.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("pointerdown", onOutside, true);
      window.removeEventListener("keydown", onKey, true);
    };
  }, [menuOpen]);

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
                if (e.key === "Enter" && !e.nativeEvent.isComposing) onCommitRename();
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
                <div className={"s-menu-wrap" + (menuOpen ? " open" : "")} ref={menuWrapRef} onClick={(e) => e.stopPropagation()}>
                  <button
                    type="button"
                    className="s-more-btn"
                    title="更多操作"
                    aria-label="更多操作"
                    aria-haspopup="menu"
                    aria-expanded={menuOpen}
                    onClick={() => setMenuOpen((v) => !v)}
                  >
                    <MoreHorizontal size={15} />
                  </button>
                  {menuOpen && (
                    <div className="s-menu" role="menu" aria-label="会话操作">
                      <button
                        type="button"
                        role="menuitem"
                        className="s-menu-item"
                        onClick={() => { onTogglePin(id); setMenuOpen(false); }}
                      >
                        {session.pinned ? <PinOff size={ICON_SIZE_SM} /> : <Pin size={ICON_SIZE_SM} />}
                        <span>{session.pinned ? "取消置顶" : "置顶会话"}</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="s-menu-item"
                        onClick={() => { setMenuOpen(false); onStartRename(id, title); }}
                      >
                        <Pencil size={ICON_SIZE_SM} />
                        <span>重命名</span>
                      </button>
                      <div className="s-menu-sep" />
                      <div className="s-menu-tags">
                        <span className="s-menu-tags-label">标签</span>
                        <div className="s-menu-tags-dots">
                          {SESSION_TAGS.map((t) => (
                            <button
                              type="button"
                              key={t.key}
                              title={t.label}
                              aria-label={`标签：${t.label}`}
                              aria-pressed={session.tag === t.key}
                              className={"s-menu-tag-dot" + (session.tag === t.key ? " active" : "")}
                              style={{ background: t.color }}
                              onClick={() => { onSetTag(id, session.tag === t.key ? null : t.key); setMenuOpen(false); }}
                            />
                          ))}
                        </div>
                      </div>
                      <div className="s-menu-sep" />
                      <button
                        type="button"
                        role="menuitem"
                        className="s-menu-item danger"
                        onClick={() => { setMenuOpen(false); onDelete(id, title); }}
                      >
                        <Trash2 size={ICON_SIZE_SM} />
                        <span>删除会话</span>
                      </button>
                    </div>
                  )}
                </div>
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

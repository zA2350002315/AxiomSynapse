import { useState } from "react";
import { hhmm } from "../../lib/format";
import { sessionCost } from "../../lib/costStore";
import { Pin, PinOff, Pencil, Trash2, Radio, Tag } from "../../lib/icons";
import { SESSION_TAGS, getTag } from "../../lib/tags";
import type { ChatMessage, ContentPart, Session } from "../../types";

function msgText(c?: string | ContentPart[]): string {
  if (!c) return "";
  if (typeof c === "string") return c.trim();
  return c
    .filter((p) => p.type === "text")
    .map((p) => (p as { text: string }).text)
    .join(" ")
    .trim();
}

function previewOf(messages: ChatMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const t = msgText(messages[i].content);
    if (t) return (messages[i].role === "user" ? "你：" : "AI：") + t;
  }
  return "（暂无消息）";
}

function fmtCost(c: number): string {
  if (c <= 0) return "¥0";
  return "¥" + (c < 1 ? c.toFixed(3) : c.toFixed(2));
}

/* 单个会话项：标题 + 预览 + 元信息 + 操作（重命名/置顶/删除） */
export function SessionItem({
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
  return (
    <div
      className={
        "session" + (active ? " active" : "") + (selectMode && selected ? " sel" : "")
      }
      onClick={() => (selectMode ? onSelect() : onSwitch())}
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
                if (e.key === "Enter") onCommitRename();
                else if (e.key === "Escape") {
                  e.preventDefault();
                  onCancelRename();
                }
              }}
              onClick={(e) => e.stopPropagation()}
            />
          ) : (
            <span className="s-name" title={title} onDoubleClick={() => onStartRename(id, title)}>
              {id.startsWith("a2a-") && (
                <span className="s-badge" title="A2A 入站会话（别的智能体发来）"><Radio size={12} /></span>
              )}
              {title}
            </span>
          )}
          {!renaming && !selectMode && <span className="s-time">{hhmm(session.ts)}</span>}
          {!renaming && !selectMode && (
            <>
              <div className="s-tag-wrap">
                <button
                  className={"s-tag-btn" + (tag ? " on" : "")}
                  title="设置标签"
                  style={tag ? { color: tag.color } : undefined}
                  onClick={(e) => { e.stopPropagation(); setTagPickerOpen(!tagPickerOpen); }}
                >
                  <Tag size={12} />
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
                {session.pinned ? <Pin size={12} /> : <PinOff size={12} />}
              </button>
              <button
                className="s-ren-btn"
                title="重命名"
                onClick={(e) => { e.stopPropagation(); onStartRename(id, title); }}
              >
                <Pencil size={12} />
              </button>
              <button
                className="s-del"
                title="删除会话"
                onClick={(e) => { e.stopPropagation(); onDelete(id, title); }}
              >
                <Trash2 size={12} />
              </button>
            </>
          )}
        </div>
        {!renaming && (
          <>
            <div className="s-preview">{previewOf(session.messages)}</div>
            <div className="s-meta">
              <span>{session.messages.length} 条</span>
              <span className="s-cost">{fmtCost(sessionCost(id))}</span>
              <span className="s-model" title="当前模型">
                {modelLabel || model}
              </span>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

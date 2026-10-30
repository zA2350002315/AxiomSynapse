/**
 * 完整体多智能体协作 v2 - 输入框组件
 *
 * 支持：
 * - 多行输入
 * - @提及 Agent
 * - 发送/打断按钮
 * - 会话状态指示
 */

import React, { useState, useRef, useEffect } from "react";
import type { AgentStatus } from "../../lib/collabV2Api";

interface CollabInputAreaProps {
  onSend: (content: string, mentions?: string[], clientMessageId?: string) => Promise<boolean>;
  onInterrupt: () => void;
  isRunning: boolean;
  agents: AgentStatus[];
  disabled?: boolean;
}

export const CollabInputArea: React.FC<CollabInputAreaProps> = ({
  onSend,
  onInterrupt,
  isRunning,
  agents,
  disabled = false,
}) => {
  const [content, setContent] = useState("");
  const [sending, setSending] = useState(false);
  const [mentions, setMentions] = useState<string[]>([]);
  const [showMentionPicker, setShowMentionPicker] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const pending = useRef<{ content: string; mentions: string; id: string } | null>(null);

  // 自动调整高度
  useEffect(() => {
    const textarea = textareaRef.current;
    if (textarea) {
      textarea.style.height = "auto";
      textarea.style.height = `${Math.min(textarea.scrollHeight, 120)}px`;
    }
  }, [content]);

  const handleSend = async () => {
    if (!content.trim() || disabled || sending) return;
    setSending(true);
    try {
      const text = content.trim();
      const mentionsKey = JSON.stringify(mentions);
      if (!pending.current || pending.current.content !== text || pending.current.mentions !== mentionsKey) {
        const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
        pending.current = { content: text, mentions: mentionsKey, id };
      }
      if (await onSend(text, mentions, pending.current.id)) { setContent(""); setMentions([]); pending.current = null; }
    } finally { setSending(false); }
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    // Enter 发送，Shift+Enter 换行
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }

    // @ 触发提及选择器
    if (e.key === "@") {
      setShowMentionPicker(true);
    }

    // Escape 关闭提及选择器
    if (e.key === "Escape") {
      setShowMentionPicker(false);
    }
  };

  const handleMentionSelect = (agent: AgentStatus) => {
    setContent((prev) => `${prev}@${agent.name} `);
    setMentions((prev) => [...prev, agent.agent_id]);
    setShowMentionPicker(false);
    textareaRef.current?.focus();
  };

  return (
    <div className="collab-v2-input-area">
      {/* @提及选择器 */}
      {showMentionPicker && (
        <div className="collab-v2-mention-picker">
          <div className="collab-v2-mention-picker-title">选择要 @ 的成员</div>
          {agents.map((agent) => (
            <div
              key={agent.agent_id}
              className="collab-v2-mention-picker-item"
              onClick={() => handleMentionSelect(agent)}
            >
              <span className="collab-v2-mention-avatar" style={{ backgroundColor: agent.color }}>
                {agent.avatar}
              </span>
              <span className="collab-v2-mention-name">{agent.name}</span>
            </div>
          ))}
        </div>
      )}

      <div className="collab-v2-input-wrapper">
        <textarea
          ref={textareaRef}
          className="collab-v2-input"
          placeholder={isRunning ? "插话或 @ 某个成员..." : "输入消息，启动协作..."}
          value={content}
          onChange={(e) => setContent(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={disabled || sending}
          rows={1}
        />

        <div className="collab-v2-input-actions">
          <button
            className="collab-v2-input-btn mention-btn"
            onClick={() => setShowMentionPicker(!showMentionPicker)}
            title="@提及成员"
          >
            @
          </button>

          {isRunning ? (
            <button
              className="collab-v2-input-btn interrupt-btn"
              onClick={onInterrupt}
              title="打断当前发言"
            >
              ⏹ 打断
            </button>
          ) : null}

          <button
            className="collab-v2-input-btn send-btn"
            onClick={handleSend}
            disabled={!content.trim() || disabled || sending}
          >
            {sending ? "发送中…" : "发送 ⏎"}
          </button>
        </div>
      </div>

      <div className="collab-v2-input-hint">
        <span>Enter 发送 · Shift+Enter 换行 · @ 提及成员</span>
      </div>
    </div>
  );
};

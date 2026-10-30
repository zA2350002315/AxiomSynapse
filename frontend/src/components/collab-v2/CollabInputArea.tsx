import React, { useState, useRef, useEffect, useId } from "react";
import type { AgentStatus } from "../../lib/collabV2Api";
import { mentionAtCursor } from "../../lib/collabView";

interface CollabInputAreaProps {
  onSend: (content: string, mentions?: string[], clientMessageId?: string) => Promise<boolean>;
  onInterrupt: () => void;
  isRunning: boolean;
  agents: AgentStatus[];
  disabled?: boolean;
  error?: string | null;
}

export const CollabInputArea: React.FC<CollabInputAreaProps> = ({ onSend, onInterrupt, isRunning, agents, disabled = false, error }) => {
  const [content, setContent] = useState("");
  const [sending, setSending] = useState(false);
  const [mention, setMention] = useState<{ start: number; query: string } | null>(null);
  const [active, setActive] = useState(0);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const pickerId = useId();
  const pending = useRef<{ content: string; mentions: string; id: string } | null>(null);
  const choices = mention ? agents.filter((agent) => `${agent.name} ${agent.role}`.toLowerCase().includes(mention.query.toLowerCase())) : [];

  useEffect(() => {
    const textarea = textareaRef.current;
    if (textarea) { textarea.style.height = "auto"; textarea.style.height = `${Math.min(textarea.scrollHeight, 120)}px`; }
  }, [content]);

  const handleSend = async () => {
    if (!content.trim() || disabled || sending) return;
    setSending(true);
    try {
      const text = content.trim();
      const mentions = agents.filter((agent) => text.includes(`@${agent.name}`)).map((agent) => agent.agent_id);
      const mentionsKey = JSON.stringify(mentions);
      if (!pending.current || pending.current.content !== text || pending.current.mentions !== mentionsKey) {
        const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
        pending.current = { content: text, mentions: mentionsKey, id };
      }
      if (await onSend(text, mentions, pending.current.id)) { setContent(""); setMention(null); pending.current = null; }
    } finally { setSending(false); }
  };

  const selectMention = (agent: AgentStatus) => {
    const textarea = textareaRef.current;
    if (!textarea || !mention) return;
    const end = textarea.selectionStart;
    const insertion = `@${agent.name} `;
    setContent(content.slice(0, mention.start) + insertion + content.slice(end));
    setMention(null);
    requestAnimationFrame(() => { textarea.focus(); textarea.setSelectionRange(mention.start + insertion.length, mention.start + insertion.length); });
  };

  return <div className="collab-v2-input-area">
    {mention && <div id={pickerId} className="collab-v2-mention-picker" role="listbox" aria-label="选择成员">
      <div className="collab-v2-mention-picker-title">选择成员</div>
      {choices.length ? choices.map((agent, index) => <button type="button" role="option" id={`${pickerId}-${index}`} aria-selected={index === active} key={agent.agent_id}
        className="collab-v2-mention-picker-item" onMouseDown={(event) => event.preventDefault()} onClick={() => selectMention(agent)}>{agent.name} · {agent.role}</button>) : <div className="collab-v2-mention-picker-title">没有匹配的成员</div>}
    </div>}
    <div className="collab-v2-input-wrapper">
      <textarea ref={textareaRef} className="collab-v2-input" placeholder={isRunning ? "补充要求或 @ 成员…" : "输入消息，继续讨论…"}
        value={content} disabled={disabled || sending} rows={1}
        aria-label="协作消息" aria-haspopup="listbox" aria-expanded={!!mention} aria-controls={mention ? pickerId : undefined} aria-activedescendant={mention && choices.length ? `${pickerId}-${Math.min(active, choices.length - 1)}` : undefined}
        onChange={(event) => { setContent(event.target.value); setMention(mentionAtCursor(event.target.value, event.target.selectionStart)); setActive(0); }}
        onClick={(event) => { setMention(mentionAtCursor(content, event.currentTarget.selectionStart)); setActive(0); }}
        onKeyUp={(event) => { if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) { setMention(mentionAtCursor(content, event.currentTarget.selectionStart)); setActive(0); } }}
        onKeyDown={(event) => {
          if (event.nativeEvent.isComposing) return;
          if (mention && event.key === "Escape") { event.preventDefault(); setMention(null); return; }
          if (mention && choices.length && ["ArrowDown", "ArrowUp"].includes(event.key)) { event.preventDefault(); setActive((value) => (value + (event.key === "ArrowDown" ? 1 : -1) + choices.length) % choices.length); return; }
          if (mention && event.key === "Enter" && !event.shiftKey) { event.preventDefault(); if (choices.length) selectMention(choices[Math.min(active, choices.length - 1)]); return; }
          if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void handleSend(); }
        }} />
      <div className="collab-v2-input-actions">
        <button type="button" className="collab-v2-input-btn mention-btn" disabled={disabled || sending} title="提及成员" onClick={() => {
          const textarea = textareaRef.current; if (!textarea) return;
          const start = textarea.selectionStart, end = textarea.selectionEnd;
          const prefix = start && !/\s/.test(content[start - 1]) ? " @" : "@";
          const next = content.slice(0, start) + prefix + content.slice(end);
          setContent(next); setMention({ start: start + prefix.length - 1, query: "" }); setActive(0);
          requestAnimationFrame(() => { textarea.focus(); textarea.setSelectionRange(start + prefix.length, start + prefix.length); });
        }}>@</button>
        {isRunning && <button type="button" className="collab-v2-input-btn interrupt-btn" onClick={onInterrupt}>打断</button>}
        <button type="button" className="collab-v2-input-btn send-btn" onClick={() => void handleSend()} disabled={!content.trim() || disabled || sending}>{sending ? "发送中…" : "发送"}</button>
      </div>
    </div>
    {error && <p className="collab-input-error" role="alert">{error}</p>}
    <div className="collab-v2-input-hint">Enter 发送 · Shift+Enter 换行 · @ 提及成员</div>
  </div>;
};

/**
 * 完整体多智能体协作 v2 - 群聊消息气泡组件
 *
 * 按发送者类型显示不同样式的消息气泡：
 * - 人类消息：右侧，用户头像
 * - Agent 消息：左侧，Agent 头像和颜色
 * - 系统消息：居中，灰色
 */

import React from "react";
import type { CollabMessage } from "../../lib/collabV2Api";

interface GroupMessageBubbleProps {
  message: CollabMessage;
}

const formatTime = (timestamp: number): string => {
  const date = new Date(timestamp * 1000);
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
};

export const GroupMessageBubble: React.FC<GroupMessageBubbleProps> = ({ message }) => {
  // 系统消息：居中显示
  if (message.sender_type === "system") {
    return (
      <div className="collab-v2-system-message">
        <div className="collab-v2-system-message-content">{message.content}</div>
      </div>
    );
  }

  // 工具调用消息
  if (message.msg_type === "tool_call") {
    const toolInfo = message.metadata?.tool_call || {};
    return (
      <div className="collab-v2-tool-call-message">
        <div className="collab-v2-tool-call-header">
          <span className="collab-v2-tool-call-icon">🔧</span>
          <span className="collab-v2-tool-call-name">{toolInfo.tool_name || "工具"}</span>
          <span className="collab-v2-tool-call-agent">
            {message.sender_avatar} {message.sender_name}
          </span>
        </div>
        {toolInfo.tool_args && (
          <div className="collab-v2-tool-call-args">
            <code>{JSON.stringify(toolInfo.tool_args, null, 2)}</code>
          </div>
        )}
      </div>
    );
  }

  // 工具结果消息
  if (message.msg_type === "tool_result") {
    const resultInfo = message.metadata?.tool_result || {};
    return (
      <div className={`collab-v2-tool-result-message ${resultInfo.success ? "success" : "error"}`}>
        <div className="collab-v2-tool-result-header">
          <span>{resultInfo.success ? "✅" : "❌"}</span>
          <span>{message.sender_name} · {resultInfo.tool_name || "工具"}</span>
          {resultInfo.duration && <span className="collab-v2-tool-result-duration">{resultInfo.duration.toFixed(1)}s</span>}
        </div>
        <div className="collab-v2-tool-result-content">
          <code>{String(resultInfo.result || message.content).slice(0, 500)}</code>
        </div>
      </div>
    );
  }

  // 人类消息：右侧
  if (message.sender_type === "human") {
    return (
      <div className="collab-v2-message human">
        <div className="collab-v2-message-content">
          <div className="collab-v2-message-bubble human-bubble">
            <div className="collab-v2-message-text">{message.content}</div>
          </div>
          <div className="collab-v2-message-meta">
            <span className="collab-v2-message-time">{formatTime(message.timestamp)}</span>
          </div>
        </div>
        <div className="collab-v2-message-avatar human-avatar">👤</div>
      </div>
    );
  }

  // Agent 消息：左侧
  return (
    <div className="collab-v2-message agent">
      <div
        className="collab-v2-message-avatar agent-avatar"
        style={{ backgroundColor: message.sender_color }}
      >
        {message.sender_avatar}
      </div>
      <div className="collab-v2-message-content">
        <div className="collab-v2-message-sender" style={{ color: message.sender_color }}>
          {message.sender_name}
        </div>
        <div
          className="collab-v2-message-bubble agent-bubble"
          style={{ borderLeftColor: message.sender_color }}
        >
          <div className="collab-v2-message-text">{message.content}</div>
        </div>
        <div className="collab-v2-message-meta">
          <span className="collab-v2-message-time">{formatTime(message.timestamp)}</span>
        </div>
      </div>
    </div>
  );
};

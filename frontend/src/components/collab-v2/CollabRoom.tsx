/**
 * 完整体多智能体协作 v2 - 群聊主界面
 *
 * 整合：
 * - 顶部工具栏（会话状态、控制按钮）
 * - 左侧 Agent 列表
 * - 中间消息区
 * - 底部输入框
 */

import React, { useEffect, useRef } from "react";
import { useCollabV2 } from "../../hooks/useCollabV2";
import { AgentRoster } from "./AgentRoster";
import { GroupMessageBubble } from "./GroupMessageBubble";
import { CollabInputArea } from "./CollabInputArea";
import { TypingIndicator } from "./TypingIndicator";

interface CollabRoomProps {
  initialRequest?: string;
  onClose?: () => void;
}

export const CollabRoom: React.FC<CollabRoomProps> = ({ initialRequest, onClose }) => {
  const {
    sessionId,
    status,
    isRunning,
    isLoading,
    error,
    messages,
    agents,
    userRequest,
    currentSpeaker,
    startSession,
    stopSession,
    pauseSession,
    resumeSession,
    sendMessage,
    interrupt,
    clearError,
  } = useCollabV2();

  const messagesEndRef = useRef<HTMLDivElement>(null);

  // 自动滚动到底部
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, currentSpeaker]);

  // 如果有初始请求，自动启动
  useEffect(() => {
    if (initialRequest && !sessionId && !isLoading) {
      startSession(initialRequest);
    }
  }, [initialRequest, sessionId, isLoading, startSession]);

  const handleStart = (request: string) => {
    if (request.trim()) {
      startSession(request.trim());
    }
  };

  // 启动界面
  if (!sessionId) {
    return (
      <div className="collab-v2-room collab-v2-start-screen">
        <div className="collab-v2-start-content">
          <div className="collab-v2-start-icon">🤝</div>
          <h2 className="collab-v2-start-title">多智能体协作</h2>
          <p className="collab-v2-start-desc">
            每个 Agent 都是独立完整体，自主决策、自主发言。
            <br />
            输入任务，让团队开始协作。
          </p>

          <div className="collab-v2-start-input-wrapper">
            <textarea
              className="collab-v2-start-input"
              placeholder="例如：帮我分析 Python 和 Go 的优缺点，给出选型建议"
              rows={3}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleStart((e.target as HTMLTextAreaElement).value);
                }
              }}
            />
            <button
              className="collab-v2-start-btn"
              onClick={(e) => {
                const textarea = e.currentTarget.previousElementSibling as HTMLTextAreaElement;
                handleStart(textarea.value);
              }}
            >
              开始协作 🚀
            </button>
          </div>

          <div className="collab-v2-start-roles">
            <span className="collab-v2-start-roles-title">团队成员：</span>
            <span className="collab-v2-role-tag" style={{ color: "#e07aa0" }}>👑 Leader</span>
            <span className="collab-v2-role-tag" style={{ color: "#7c9eff" }}>🔍 研究员</span>
            <span className="collab-v2-role-tag" style={{ color: "#1f9d61" }}>📊 分析师</span>
            <span className="collab-v2-role-tag" style={{ color: "#faad14" }}>✍️ 写手</span>
          </div>
        </div>

        {isLoading && (
          <div className="collab-v2-loading-overlay">
            <div className="collab-v2-loading-spinner"></div>
            <p>正在组建团队...</p>
          </div>
        )}
      </div>
    );
  }

  // 协作主界面
  return (
    <div className="collab-v2-room">
      {/* 顶部工具栏 */}
      <div className="collab-v2-toolbar">
        <div className="collab-v2-toolbar-left">
          <span className="collab-v2-toolbar-icon">🤝</span>
          <span className="collab-v2-toolbar-title">多智能体协作</span>
          <span className={`collab-v2-toolbar-status status-${status}`}>
            {status === "running" && "🟢 运行中"}
            {status === "paused" && "🟡 已暂停"}
            {status === "completed" && "✅ 已完成"}
            {status === "stopped" && "⏹ 已停止"}
            {status === "failed" && "❌ 失败"}
          </span>
        </div>

        <div className="collab-v2-toolbar-right">
          {isRunning && (
            <>
              <button className="collab-v2-toolbar-btn" onClick={pauseSession}>
                ⏸ 暂停
              </button>
              <button className="collab-v2-toolbar-btn danger" onClick={stopSession}>
                ⏹ 停止
              </button>
            </>
          )}
          {status === "paused" && (
            <button className="collab-v2-toolbar-btn primary" onClick={resumeSession}>
              ▶ 继续
            </button>
          )}
          {onClose && (
            <button className="collab-v2-toolbar-btn" onClick={onClose}>
              ✕ 关闭
            </button>
          )}
        </div>
      </div>

      {/* 用户请求 */}
      {userRequest && (
        <div className="collab-v2-user-request">
          <span className="collab-v2-user-request-label">📋 任务：</span>
          <span className="collab-v2-user-request-text">{userRequest}</span>
        </div>
      )}

      {/* 错误提示 */}
      {error && (
        <div className="collab-v2-error-banner">
          <span>❌ {error}</span>
          <button onClick={clearError}>✕</button>
        </div>
      )}

      {/* 主体区域 */}
      <div className="collab-v2-main">
        {/* 左侧 Agent 列表 */}
        <div className="collab-v2-sidebar">
          <AgentRoster agents={agents} currentSpeaker={currentSpeaker} />
        </div>

        {/* 中间消息区 */}
        <div className="collab-v2-messages">
          {messages.length === 0 ? (
            <div className="collab-v2-empty-messages">
              <div className="collab-v2-empty-icon">💬</div>
              <p>等待团队发言...</p>
            </div>
          ) : (
            messages.map((msg) => (
              <GroupMessageBubble key={msg.msg_id} message={msg} />
            ))
          )}

          <TypingIndicator agents={agents} currentSpeaker={currentSpeaker} />
          <div ref={messagesEndRef} />
        </div>
      </div>

      {/* 底部输入框 */}
      <div className="collab-v2-input-container">
        <CollabInputArea
          onSend={sendMessage}
          onInterrupt={interrupt}
          isRunning={isRunning}
          agents={agents}
          disabled={status === "completed" || status === "stopped" || status === "failed"}
        />
      </div>
    </div>
  );
};

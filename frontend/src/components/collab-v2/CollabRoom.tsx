/**
 * 完整体多智能体协作 v2 - 群聊主界面
 *
 * 整合：
 * - 顶部工具栏（会话状态、控制按钮）
 * - 左侧 Agent 列表
 * - 中间消息区
 * - 底部输入框
 */

import React, { useEffect, useRef, useState } from "react";
import { useCollabV2 } from "../../hooks/useCollabV2";
import { collabV2Api, type HistoryItem, type CollabArtifact, type CollabArtifactPreview } from "../../lib/collabV2Api";
import { useCollabStore } from "../../store/collab";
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
    connected,
    acceptance,
    messages,
    agents,
    userRequest,
    currentSpeaker,
    startSession,
    openHistory,
    newSession,
    stopSession,
    pauseSession,
    resumeSession,
    sendMessage,
    interrupt,
    clearError,
  } = useCollabV2();

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const [interrupted, setInterrupted] = useState<HistoryItem[]>([]);
  const [historyError, setHistoryError] = useState("");
  const [artifacts, setArtifacts] = useState<CollabArtifact[] | null>(null);
  const [preview, setPreview] = useState<CollabArtifactPreview | null>(null);
  const [checked, setChecked] = useState<Record<string, string>>({});
  const [artifactError, setArtifactError] = useState("");
  const [reviewBusy, setReviewBusy] = useState(false);

  useEffect(() => {
    setArtifacts(null); setPreview(null); setChecked({}); setArtifactError("");
    if (!sessionId || status !== "completed") return;
    let active = true;
    collabV2Api.getArtifacts(sessionId).then((items) => {
      if (!Array.isArray(items)) throw new Error("无法读取产物");
      if (active) setArtifacts(items);
    }).catch((e) => { if (active) setArtifactError(e instanceof Error ? e.message : "无法读取产物"); });
    return () => { active = false; };
  }, [sessionId, status]);

  const inspectArtifact = async (path: string) => {
    if (!sessionId) return;
    setReviewBusy(true); setArtifactError("");
    try {
      const result = await collabV2Api.inspectArtifact(sessionId, path);
      if (!result?.sha256) throw new Error("无法读取产物");
      setPreview(result);
    } catch (e) { setArtifactError(e instanceof Error ? e.message : "无法读取产物"); }
    finally { setReviewBusy(false); }
  };
  const acceptArtifacts = async () => {
    if (!sessionId) return;
    setReviewBusy(true); setArtifactError("");
    try {
      const result = await collabV2Api.acceptSession(sessionId, checked);
      if (result?.task_acceptance?.status !== "user_confirmed") throw new Error("验收未完成，产物可能已变化，请重新检查");
      if (useCollabStore.getState().sessionId === sessionId) useCollabStore.getState().setAcceptance("user_confirmed");
    } catch (e) { setArtifactError(e instanceof Error ? e.message : "验收未完成"); }
    finally { setReviewBusy(false); }
  };

  useEffect(() => {
    if (sessionId) return;
    let active = true;
    collabV2Api.listHistory().then((items) => {
      if (active) setInterrupted(items.filter((item) => item.status === "running" || item.status === "paused"));
    }).catch(() => { if (active) setHistoryError("无法读取可恢复的协作会话"); });
    return () => { active = false; };
  }, [sessionId]);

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
          {(error || historyError) && <div className="collab-v2-error-banner" role="alert">{error || historyError}</div>}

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
            <span className="collab-v2-role-tag" style={{ color: "#faad14" }}>✍️ 写手</span>
          </div>
          {interrupted.length > 0 && <div className="collab-v2-start-roles">
            <span>未结束的协作：</span>
            {interrupted.map((item) => <button key={item.session_id} className="collab-v2-toolbar-btn" onClick={() => void openHistory(item.session_id)}>{item.user_request || item.session_id}</button>)}
          </div>}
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
            {status === "completed" && (acceptance === "user_confirmed" ? "讨论结束 · 已人工确认产物" : "讨论结束 · 待验收")}
            {status === "stopped" && "⏹ 已停止"}
            {status === "failed" && "❌ 失败"}
          </span>
          {!connected && <span role="status">实时连接未建立，请检查网络或重新打开面板</span>}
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
            <button className="collab-v2-toolbar-btn primary" onClick={() => {
              if (window.confirm("继续前请检查已有文件和外部操作。恢复后智能体可能再次调用工具，是否继续？")) void resumeSession();
            }}>
              ▶ 继续
            </button>
          )}
          {(status === "completed" || status === "stopped" || status === "failed") &&
            <button className="collab-v2-toolbar-btn" onClick={newSession}>新协作</button>}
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

      {status === "completed" && <section className="collab-v2-user-request" aria-label="检查协作产物">
        <strong>检查协作产物</strong>
        <p>查看实际文件并确认是否符合任务要求。确认时会重新检查文件是否变化。</p>
        {artifactError && <p role="alert">{artifactError}</p>}
        {artifacts === null && !artifactError && <p>正在读取产物…</p>}
        {artifacts?.length === 0 && <p>没有发现可检查的文件；讨论结果尚未通过产物验收。</p>}
        {artifacts?.map((item) => <button key={item.path} className="collab-v2-toolbar-btn" disabled={reviewBusy} onClick={() => void inspectArtifact(item.path)}>{checked[item.path] ? "✓ " : ""}{item.name || item.path}</button>)}
        {preview && <div><p>{preview.path}</p>{preview.binary ? <p>无法预览此文件，请在工作目录打开检查。</p> : <pre style={{ maxHeight: 180, overflow: "auto", whiteSpace: "pre-wrap" }}>{preview.content || "（空文件）"}</pre>}
          {preview.truncated && <p>仅显示部分内容，请打开文件检查完整内容。</p>}
          <button className="collab-v2-toolbar-btn" onClick={() => { setChecked((items) => ({ ...items, [preview.path]: preview.sha256 })); setPreview(null); }}>确认已检查此文件</button>
          <button className="collab-v2-toolbar-btn" onClick={() => setPreview(null)}>关闭预览</button>
        </div>}
        {Object.keys(checked).length > 0 && <button className="collab-v2-toolbar-btn primary" disabled={reviewBusy} onClick={() => void acceptArtifacts()}>确认所选产物符合任务要求</button>}
      </section>}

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

/**
 * 完整体多智能体协作 v2 - 群聊主界面
 *
 * 整合：
 * - 顶部工具栏（会话状态、控制按钮）
 * - 左侧 Agent 列表
 * - 中间消息区
 * - 底部输入框
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import { useCollabV2 } from "../../hooks/useCollabV2";
import { collabV2Api, type HistoryItem, type CollabArtifact, type CollabArtifactPreview } from "../../lib/collabV2Api";
import { useCollabStore } from "../../store/collab";
import { AgentRoster } from "./AgentRoster";
import { GroupMessageBubble, ToolMessageCard } from "./GroupMessageBubble";
import { groupCollabMessages, nearBottom } from "../../lib/collabView";
import { CollabInputArea } from "./CollabInputArea";
import { TypingIndicator } from "./TypingIndicator";
import { ArrowUp, Handshake, Pause, Play, Square, X, FileText, MessageSquare } from "../../lib/icons";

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
    interrupted: wasInterrupted,
    pendingApprovals,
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
    resolveApproval,
    sendMessage,
    interrupt,
    clearError,
  } = useCollabV2();

  const messagesRef = useRef<HTMLDivElement>(null);
  const followRef = useRef(true);
  const [hasNewMessages, setHasNewMessages] = useState(false);
  const [selectedAgent, setSelectedAgent] = useState<string | null>(null);
  const [showResume, setShowResume] = useState(false);
  const resumeRef = useRef<HTMLElement>(null);
  const resumeTriggerRef = useRef<HTMLButtonElement>(null);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [historyError, setHistoryError] = useState("");
  const [artifacts, setArtifacts] = useState<CollabArtifact[] | null>(null);
  const [preview, setPreview] = useState<CollabArtifactPreview | null>(null);
  const [checked, setChecked] = useState<Record<string, string>>({});
  const [artifactError, setArtifactError] = useState("");
  const [reviewBusy, setReviewBusy] = useState(false);
  const [approvalBusy, setApprovalBusy] = useState<string | null>(null);
  const [acceptanceUnavailable, setAcceptanceUnavailable] = useState(false);
  const [startRequest, setStartRequest] = useState("");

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

  useEffect(() => {
    if (acceptance !== "invalidated" || !sessionId) return;
    setChecked({}); setPreview(null);
    let active = true;
    collabV2Api.getArtifacts(sessionId).then((items) => { if (active && Array.isArray(items)) setArtifacts(items); })
      .catch(() => { if (active) setArtifactError("无法重新读取产物，请重试"); });
    return () => { active = false; };
  }, [sessionId, acceptance]);

  useEffect(() => {
    if (!sessionId || status !== "completed" || acceptance !== "user_confirmed") { setAcceptanceUnavailable(false); return; }
    let active = true;
    let checking = false;
    const refresh = () => { if (checking) return; checking = true; void collabV2Api.getSession(sessionId).then((data) => {
      if (!data?.task_acceptance?.status) throw new Error("无法复核验收状态");
      if (active) { setAcceptanceUnavailable(false); useCollabStore.getState().setAcceptance(data.task_acceptance.status); }
    }).catch(() => { if (active) setAcceptanceUnavailable(true); }).finally(() => { checking = false; }); };
    refresh();
    const timer = setInterval(refresh, 10000);
    return () => { active = false; clearInterval(timer); };
  }, [sessionId, status, acceptance]);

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
  const acceptArtifacts = async (messageId?: string) => {
    if (!sessionId) return;
    setReviewBusy(true); setArtifactError("");
    try {
      const result = await collabV2Api.acceptSession(sessionId, messageId ? {} : checked, messageId);
      if (result?.task_acceptance?.status !== "user_confirmed") throw new Error("验收未完成，产物可能已变化，请重新检查");
      if (useCollabStore.getState().sessionId === sessionId) useCollabStore.getState().setAcceptance("user_confirmed");
    } catch (e) { setArtifactError(e instanceof Error ? e.message : "验收未完成"); }
    finally { setReviewBusy(false); }
  };

  useEffect(() => {
    if (sessionId) return;
    let active = true;
    collabV2Api.listHistory().then((items) => {
      if (active) { setHistory(items); setHistoryError(""); }
    }).catch(() => { if (active) setHistoryError("无法读取协作历史"); });
    return () => { active = false; };
  }, [sessionId]);

  useEffect(() => {
    const list = messagesRef.current;
    if (!list) return;
    if (followRef.current) { list.scrollTop = list.scrollHeight; setHasNewMessages(false); }
    else setHasNewMessages(true);
  }, [messages, currentSpeaker]);
  useEffect(() => { followRef.current = true; setHasNewMessages(false); setSelectedAgent(null); }, [sessionId]);
  useEffect(() => { followRef.current = true; setHasNewMessages(false); const el = messagesRef.current; if (el) el.scrollTop = el.scrollHeight; }, [selectedAgent]);
  useEffect(() => { if (showResume) resumeRef.current?.querySelector<HTMLButtonElement>("button")?.focus(); }, [showResume]);

  const visibleMessages = useMemo(() => selectedAgent ? messages.filter((message) => message.sender_id === selectedAgent) : messages, [messages, selectedAgent]);
  const items = useMemo(() => groupCollabMessages(visibleMessages), [visibleMessages]);
  const latestResult = useMemo(() => [...messages].reverse().find((message) => message.sender_type === "agent" && message.msg_type === "text" && message.content.trim()), [messages]);
  const latestTool = useMemo(() => [...messages].reverse().find((message) => message.msg_type === "tool_result"), [messages]);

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
        {onClose && <button type="button" className="collab-start-close" aria-label="关闭协作" onClick={onClose}><X size={18} /></button>}
        <div className="collab-v2-start-content">
          <div className="collab-v2-start-icon"><Handshake size={25} strokeWidth={1.5} /></div>
          <p className="collab-start-eyebrow">COLLABORATION</p>
          <h2 className="collab-v2-start-title">让团队一起完成任务</h2>
          <p className="collab-v2-start-desc">
            描述你想完成的事。团队会分工协作，你可以随时查看过程并补充要求。
          </p>
          {(error || historyError) && <div className="collab-v2-error-banner" role="alert">{error || historyError}</div>}

          <div className="collab-v2-start-input-wrapper">
            <textarea
              className="collab-v2-start-input"
              aria-label="协作任务"
              placeholder="例如：帮我分析 Python 和 Go 的优缺点，给出选型建议"
              rows={3}
              value={startRequest}
              disabled={isLoading}
              onChange={(e) => setStartRequest(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  if (!isLoading) handleStart(startRequest);
                }
              }}
            />
            <button
              className="collab-v2-start-btn"
              disabled={isLoading || !startRequest.trim()}
              onClick={() => handleStart(startRequest)}
            >
              开始协作 <ArrowUp size={16} />
            </button>
          </div>

          <div className="collab-v2-start-roles">
            <span className="collab-v2-start-roles-title">默认团队</span>
            <span className="collab-v2-role-tag">协调</span>
            <span className="collab-v2-role-tag">研究</span>
            <span className="collab-v2-role-tag">写作</span>
          </div>
          {history.length > 0 && <section className="collab-history-list" aria-label="协作历史">
            <h3>最近的协作</h3>
            {history.map((item) => <button key={item.session_id} className="collab-history-entry" disabled={isLoading} onClick={() => void openHistory(item.session_id)}>
              <span>{item.user_request || item.session_id}</span><small>{item.status === "completed" ? "已结束" : item.status === "stopped" ? "已停止" : item.status === "failed" ? "失败" : "待恢复"} · {item.message_count} 条记录</small>
            </button>)}
          </section>}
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
          <span className="collab-v2-toolbar-icon"><Handshake size={17} /></span>
          <span className="collab-v2-toolbar-title">多智能体协作</span>
          <span className={`collab-v2-toolbar-status status-${status}`}>
            {status === "running" && "运行中"}
            {status === "pausing" && "正在暂停 · 等待当前执行结束"}
            {status === "paused" && (Object.keys(pendingApprovals).length ? "已暂停 · 等待审批" : wasInterrupted ? "中断 · 待恢复" : "已暂停")}
            {status === "completed" && (acceptance === "user_confirmed" ? (acceptanceUnavailable ? "已人工确认 · 暂无法复核" : "已人工确认所选内容") : acceptance === "invalidated" ? "产物已变化 · 请重新检查" : "讨论结束 · 待检查")}
            {status === "stopped" && "已停止"}
            {status === "failed" && "执行失败"}
          </span>
          {!connected && <span role="status">实时连接未建立，请检查网络或重新打开面板</span>}
        </div>

        <div className="collab-v2-toolbar-right">
          <button className="collab-v2-toolbar-btn" onClick={newSession}>协作历史</button>
          {isRunning && (
            <>
              <button className="collab-v2-toolbar-btn" onClick={pauseSession}>
                <Pause size={14} /> 暂停
              </button>
              <button className="collab-v2-toolbar-btn danger" onClick={stopSession}>
                <Square size={13} /> 停止
              </button>
            </>
          )}
          {(status === "pausing" || status === "paused") && <button className="collab-v2-toolbar-btn danger" onClick={stopSession}><Square size={13} /> 停止</button>}
          {status === "paused" && (
            <button ref={resumeTriggerRef} className="collab-v2-toolbar-btn primary" disabled={Object.keys(pendingApprovals).length > 0} onClick={() => setShowResume(true)}>
              <Play size={14} /> 继续
            </button>
          )}
          {(status === "completed" || status === "stopped" || status === "failed") &&
            <button className="collab-v2-toolbar-btn" onClick={newSession}>新协作</button>}
          {onClose && (
            <button className="collab-v2-toolbar-btn" onClick={onClose}>
              <X size={15} /> 关闭
            </button>
          )}
        </div>
      </div>

      {/* 用户请求 */}
      {userRequest && (
        <div className="collab-v2-user-request">
          <span className="collab-v2-user-request-label">当前任务</span>
          <span className="collab-v2-user-request-text">{userRequest}</span>
        </div>
      )}

      {/* 错误提示 */}
      {error && !error.startsWith("消息未确认") && (
        <div className="collab-v2-error-banner">
          <span>❌ {error}</span>
          <button onClick={clearError}>✕</button>
        </div>
      )}

      {(status === "paused" || status === "pausing") && Object.entries(pendingApprovals).map(([agentId, approval]) => <section key={agentId} className="collab-v2-error-banner" role="status">
        <div><strong>{agents.find((agent) => agent.agent_id === agentId)?.name || agentId} 的工具调用等待审批</strong>
          {approval.task && <p>{String(approval.task)}</p>}<pre>{JSON.stringify(approval.tool_call || {}, null, 2)}</pre>
          <p>{approval.resolution_state === "outcome_unknown" ? "审批执行结果不确定，请核对已有文件或外部操作；为避免重复执行，请停止会话后处理。" : approval.resolution_state === "resolving" ? "正在处理审批，请勿重复操作。" : "审批完成后会保持暂停，请核对结果再继续。"}</p></div>
        <div>{!approval.resolution_state && (["approve", "reject"] as const).map((decision) => <button key={decision} className="collab-v2-toolbar-btn" disabled={status !== "paused" || !!approvalBusy} onClick={() => {
          setApprovalBusy(agentId); void resolveApproval(agentId, decision).finally(() => setApprovalBusy(null));
        }}>{decision === "approve" ? "批准" : "拒绝"}</button>)}</div>
      </section>)}

      {/* 主体区域 */}
      <div className="collab-v2-main">
        {/* 左侧 Agent 列表 */}
        <div className="collab-v2-sidebar">
          <AgentRoster agents={agents} currentSpeaker={currentSpeaker} messages={messages} selected={selectedAgent} onSelect={setSelectedAgent} />
        </div>

        {/* 中间消息区 */}
        <div className="collab-messages-wrap">
        <div className="collab-conversation-heading"><div><strong>{selectedAgent ? `${agents.find((agent) => agent.agent_id === selectedAgent)?.name || "成员"}的动态` : "协作动态"}</strong><span>讨论与工具记录</span></div>{selectedAgent && <button onClick={() => setSelectedAgent(null)}>查看全部</button>}</div>
        <div className="collab-v2-messages" ref={messagesRef} onScroll={(event) => {
          const el = event.currentTarget; followRef.current = nearBottom(el.scrollHeight, el.clientHeight, el.scrollTop);
          if (followRef.current) setHasNewMessages(false);
        }}>
          {visibleMessages.length === 0 ? (
            <div className="collab-v2-empty-messages">
              <div className="collab-v2-empty-icon"><MessageSquare size={24} /></div>
              <p>团队正在准备，讨论会显示在这里。</p>
            </div>
          ) : (
            items.map((item) => item.kind === "message" ? <GroupMessageBubble key={item.message.msg_id} message={item.message} /> : <ToolMessageCard key={item.id} start={item.start} result={item.result} />)
          )}

          <TypingIndicator agents={selectedAgent ? agents.filter((agent) => agent.agent_id === selectedAgent) : agents} currentSpeaker={currentSpeaker} />
        </div>
        {hasNewMessages && <button className="collab-jump" onClick={() => { const el = messagesRef.current; if (el) el.scrollTop = el.scrollHeight; followRef.current = true; setHasNewMessages(false); }}>有新消息 · 回到底部</button>}
        </div>
        <aside className="collab-results" aria-label="任务结果与产物">
          <h3>任务结果</h3>
          {latestTool && <p>最近工具：{latestTool.sender_name} · {latestTool.metadata?.tool_result?.tool_name || "工具"} · {latestTool.metadata?.tool_result?.success === true ? "成功" : latestTool.metadata?.tool_result?.success === false ? "失败" : "结果待确认"}</p>}
          {status === "completed" && latestResult && <div className="collab-result-card"><strong>最后一条成员回复 · {latestResult.sender_name}</strong><p>{latestResult.content}</p>
            {!latestResult.content.trimStart().startsWith("[出错]") && <button className="collab-v2-toolbar-btn" disabled={reviewBusy} onClick={() => void acceptArtifacts(latestResult.msg_id)}>确认此回复符合任务要求</button>}</div>}
          <h3><FileText size={14} /> 文件产物</h3>
          {!!artifacts?.length && <p>已检查 {Object.keys(checked).length} / {artifacts.length} 个文件</p>}
          {status !== "completed" && <p>讨论结束后可检查文件产物。</p>}
          {status === "completed" && artifacts === null && !artifactError && <p>正在读取产物…</p>}
          {artifactError && <p role="alert">{artifactError}；请重新打开并检查文件。</p>}
          {artifacts?.length === 0 && <p>没有发现文件产物，可检查上方成员回复。</p>}
          {artifacts?.map((item) => <button key={item.path} className="collab-artifact-item" disabled={reviewBusy} onClick={() => void inspectArtifact(item.path)}><strong>{checked[item.path] ? "✓ " : ""}{item.name || item.path}</strong><small>{item.sources?.join("、") || "协作产物"} · {checked[item.path] ? "已检查" : "待检查"}</small></button>)}
          {preview && <section className="collab-result-card"><strong>{preview.path}</strong>{preview.binary ? <p>无法预览此文件，请在工作目录打开检查。</p> : <pre>{preview.content || "（空文件）"}</pre>}
            {preview.truncated && <p>仅显示部分内容，请打开文件检查完整内容。</p>}
            <button className="collab-v2-toolbar-btn" onClick={() => { setChecked((value) => ({ ...value, [preview.path]: preview.sha256 })); setPreview(null); }}>确认已检查</button>
            <button className="collab-v2-toolbar-btn" onClick={() => setPreview(null)}>关闭</button></section>}
          {Object.keys(checked).length > 0 && <button className="collab-v2-toolbar-btn primary" disabled={reviewBusy} onClick={() => void acceptArtifacts()}>确认所选文件符合任务要求</button>}
        </aside>
      </div>

      {/* 底部输入框 */}
      <div className="collab-v2-input-container">
        <CollabInputArea
          onSend={sendMessage}
          onInterrupt={interrupt}
          isRunning={isRunning}
          agents={agents}
          disabled={status === "completed" || status === "stopped" || status === "failed"}
          error={error?.startsWith("消息未确认") ? error : null}
        />
      </div>
      {showResume && <div className="collab-resume-overlay" role="presentation"><section ref={resumeRef} role="dialog" aria-modal="true" aria-labelledby="collab-resume-title" className="collab-resume-dialog" onKeyDown={(event) => {
        if (event.key === "Escape") { event.stopPropagation(); setShowResume(false); requestAnimationFrame(() => resumeTriggerRef.current?.focus()); }
        if (event.key === "Tab") { const controls = event.currentTarget.querySelectorAll<HTMLElement>("summary, button"); if (controls.length && ((event.shiftKey && document.activeElement === controls[0]) || (!event.shiftKey && document.activeElement === controls[controls.length - 1]))) { event.preventDefault(); controls[event.shiftKey ? controls.length - 1 : 0].focus(); } }
      }}>
        <h3 id="collab-resume-title">继续协作</h3><p>已有 {messages.length} 条记录。{latestTool ? `最近工具：${latestTool.sender_name} · ${latestTool.metadata?.tool_result?.tool_name || "工具"}。` : "尚无工具结果记录。"}</p>
        <details><summary>查看最近记录</summary>{messages.filter((message) => message.msg_type === "text").slice(-3).map((message) => <p key={message.msg_id}>{message.sender_name}：{message.content.slice(0, 180)}</p>)}</details>
        <p>恢复前请检查已有文件和外部操作；智能体可能再次调用工具并产生副作用。</p>
        <button className="collab-v2-toolbar-btn" onClick={() => { setShowResume(false); requestAnimationFrame(() => resumeTriggerRef.current?.focus()); }}>取消</button>
        <button className="collab-v2-toolbar-btn primary" onClick={() => { setShowResume(false); void resumeSession(); }}>确认并继续</button>
      </section></div>}
    </div>
  );
};

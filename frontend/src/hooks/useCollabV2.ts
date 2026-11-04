/**
 * 完整体多智能体协作 v2 - React Hook
 *
 * 状态全局化（zustand store）+ WS 客户端模块级单例：
 * 面板关闭再打开不丢会话，自动重连 WS，消息/agent 状态全保留。
 */

import { useCallback, useEffect, useRef } from "react";
import {
  collabV2Api,
  CollabV2WsClient,
  type AgentStatus,
  type CollabMessage,
  type SessionStatus,
  type SessionStatusData,
  type PendingApprovals,
} from "../lib/collabV2Api";
import { useCollabStore } from "../store/collab";

export interface UseCollabV2Return {
  sessionId: string | null;
  status: SessionStatus | null;
  isRunning: boolean;
  isLoading: boolean;
  error: string | null;
  connected: boolean;
  acceptance: string;
  interrupted: boolean;
  pendingApprovals: PendingApprovals;
  messages: CollabMessage[];
  agents: AgentStatus[];
  userRequest: string;
  currentSpeaker: string | null;
  startSession: (userRequest: string, roles?: string[]) => Promise<void>;
  openHistory: (sessionId: string) => Promise<void>;
  newSession: () => void;
  stopSession: () => Promise<void>;
  pauseSession: () => Promise<void>;
  resumeSession: () => Promise<void>;
  resolveApproval: (agentId: string, decision: "approve" | "reject") => Promise<void>;
  sendMessage: (content: string, mentions?: string[], clientMessageId?: string) => Promise<boolean>;
  interrupt: () => void;
  clearError: () => void;
}

/* ===== 模块级单例：跨组件挂载/卸载保持 WS 连接 ===== */
let wsClient: CollabV2WsClient | null = null;
let heartbeat: ReturnType<typeof setInterval> | null = null;
let listenersBound = false;

function teardownWs() {
  useCollabStore.getState().setConnected(false);
  if (heartbeat) {
    clearInterval(heartbeat);
    heartbeat = null;
  }
  if (wsClient) {
    wsClient.disconnect();
    wsClient = null;
  }
  listenersBound = false;
}

function bindWsListeners() {
  if (!wsClient || listenersBound) return;
  listenersBound = true;
  const store = useCollabStore.getState;

  wsClient.on("connected", () => {
  });

  wsClient.on("connection", (data) => store().setConnected(data.connected === true));

  wsClient.on("message", (data) => {
    store().appendMessage(data as unknown as CollabMessage);
  });

  wsClient.on("message_history", (data) => {
    store().setMessages(((data as { messages: CollabMessage[] }).messages) || []);
  });

  wsClient.on("agent_state", (data) => {
    const d = data as { agent_id: string; state: string; action: string | null };
    store().updateAgent(d.agent_id, {
      state: d.state as AgentStatus["state"],
      current_action: d.action,
    });
  });

  wsClient.on("session_state", (data) => {
    const d = data as unknown as SessionStatusData;
    const s = store();
    s.setStatus(d.status);
    s.setAcceptance(d.task_acceptance?.status || "not_configured");
    s.setInterrupted(!!d.interrupted);
    s.setPendingApprovals(d.pending_approvals || {});
    if (d.agents?.length) s.setAgents(d.agents);
    s.setCurrentSpeaker(d.current_speaker);
    if (d.user_request) s.setUserRequest(d.user_request);
  });

  wsClient.on("error", (data) => {
    store().setError((data as { error: string }).error);
  });
}

export async function openCollabHistory(sid: string): Promise<void> {
  const s = useCollabStore.getState();
  s.setIsLoading(true);
  s.setError(null);
  try {
    let data: SessionStatusData;
    try {
      data = await collabV2Api.getSession(sid);
      if (!data?.session_id) throw new Error("会话不在内存中");
    } catch {
      data = await collabV2Api.restoreHistory(sid);
      if (!data?.session_id) throw new Error("无法恢复会话");
    }
    s.setMessages([]);
    s.setSessionId(data.session_id);
    s.setStatus(data.status);
    s.setAcceptance(data.task_acceptance?.status || "not_configured");
    s.setInterrupted(!!data.interrupted);
    s.setPendingApprovals(data.pending_approvals || {});
    s.setAgents(data.agents || []);
    s.setUserRequest(data.user_request);
  } catch (e) {
    s.setError(e instanceof Error ? e.message : "无法打开会话");
  } finally { s.setIsLoading(false); }
}

export function useCollabV2(): UseCollabV2Return {
  const sessionId = useCollabStore((s) => s.sessionId);
  const status = useCollabStore((s) => s.status);
  const messages = useCollabStore((s) => s.messages);
  const agents = useCollabStore((s) => s.agents);
  const userRequest = useCollabStore((s) => s.userRequest);
  const currentSpeaker = useCollabStore((s) => s.currentSpeaker);
  const isLoading = useCollabStore((s) => s.isLoading);
  const error = useCollabStore((s) => s.error);
  const connected = useCollabStore((s) => s.connected);
  const acceptance = useCollabStore((s) => s.acceptance);
  const interrupted = useCollabStore((s) => s.interrupted);
  const pendingApprovals = useCollabStore((s) => s.pendingApprovals);

  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  // 自动滚动（消息变化时）
  useEffect(() => {
    const t = setTimeout(() => {
      messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }, 100);
    return () => clearTimeout(t);
  }, [messages, currentSpeaker]);

  // 挂载/切换会话时：断开旧 WS，连接新 WS + 拉历史
  useEffect(() => {
    if (!sessionId) { teardownWs(); return; }
    // 会话变了或没有 WS，重建连接
    if (!wsClient || wsClient.sessionId !== sessionId) {
      teardownWs();
      wsClient = new CollabV2WsClient(sessionId);
      bindWsListeners();
      wsClient.connect();
      heartbeat = setInterval(() => wsClient?.ping(), 30000);
    }
  }, [sessionId]);

  // 卸载时断开 WS
  useEffect(() => {
    return () => teardownWs();
  }, []);

  const openHistory = useCallback(openCollabHistory, []);

  const startSession = useCallback(async (request: string, roles?: string[]) => {
    const s = useCollabStore.getState();
    s.setIsLoading(true);
    s.setError(null);
    s.setMessages([]);
    s.setAgents([]);
    s.setAcceptance("not_configured");
    s.setInterrupted(false);
    s.setPendingApprovals({});

    try {
      const result = await collabV2Api.createSession(request, roles);
      s.setSessionId(result.session_id);
      s.setStatus(result.status as SessionStatus);
      s.setAgents(result.agents);
      s.setUserRequest(request);

      teardownWs();
      wsClient = new CollabV2WsClient(result.session_id);
      bindWsListeners();
      wsClient.connect();
      heartbeat = setInterval(() => wsClient?.ping(), 30000);
    } catch (e: any) {
      s.setError(e.message || "Failed to start session");
    } finally {
      s.setIsLoading(false);
    }
  }, []);

  const stopSession = useCallback(async () => {
    const sid = useCollabStore.getState().sessionId;
    if (!sid) return;
    try {
      await collabV2Api.stopSession(sid);
      useCollabStore.getState().setStatus("stopped");
    } catch (e: any) {
      useCollabStore.getState().setError(e.message);
    }
  }, []);

  const pauseSession = useCallback(async () => {
    const sid = useCollabStore.getState().sessionId;
    if (!sid) return;
    try {
      const result = await collabV2Api.pauseSession(sid);
      if (result?.status) useCollabStore.getState().setStatus(result.status);
    } catch (e: any) {
      useCollabStore.getState().setError(e.message);
    }
  }, []);

  const resumeSession = useCallback(async () => {
    const sid = useCollabStore.getState().sessionId;
    if (!sid) return;
    try {
      const result = await collabV2Api.resumeSession(sid);
      if (result?.status) useCollabStore.getState().setStatus(result.status);
    } catch (e: any) {
      useCollabStore.getState().setError(e.message);
    }
  }, []);

  const resolveApproval = useCallback(async (agentId: string, decision: "approve" | "reject") => {
    const sid = useCollabStore.getState().sessionId;
    if (!sid) return;
    try {
      const result = await collabV2Api.resolveApproval(sid, agentId, decision);
      if (!result?.session_id) throw new Error("审批未确认，请检查会话状态");
      if (useCollabStore.getState().sessionId === sid) {
        useCollabStore.getState().setStatus(result.status);
        useCollabStore.getState().setPendingApprovals(result.pending_approvals || {});
        useCollabStore.getState().clearError();
      }
    } catch (e) { useCollabStore.getState().setError(e instanceof Error ? e.message : "审批失败"); }
  }, []);

  const sendMessage = useCallback(async (content: string, mentions: string[] = [], clientMessageId?: string) => {
    const sid = useCollabStore.getState().sessionId;
    if (!sid) return false;
    try {
      const message = await collabV2Api.sendMessage(sid, content, mentions, clientMessageId);
      if (!message?.msg_id) throw new Error("服务器未确认消息");
      if (useCollabStore.getState().sessionId === sid) { useCollabStore.getState().appendMessage(message); useCollabStore.getState().clearError(); }
      return true;
    } catch (e) {
      useCollabStore.getState().setError(`消息未确认：${e instanceof Error ? e.message : "发送失败"}。内容已保留，请先检查消息列表再重试。`);
      return false;
    }
  }, []);

  const interrupt = useCallback(() => {
    wsClient?.interrupt();
  }, []);

  const clearError = useCallback(() => {
    useCollabStore.getState().clearError();
  }, []);

  const newSession = useCallback(() => {
    teardownWs();
    useCollabStore.getState().reset();
  }, []);

  return {
    sessionId,
    status,
    isRunning: status === "running",
    isLoading,
    error,
    connected,
    acceptance,
    interrupted,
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
  };
}

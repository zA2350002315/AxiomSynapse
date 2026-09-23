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
} from "../lib/collabV2Api";
import { useCollabStore } from "../store/collab";

export interface UseCollabV2Return {
  sessionId: string | null;
  status: SessionStatus | null;
  isRunning: boolean;
  isLoading: boolean;
  error: string | null;
  messages: CollabMessage[];
  agents: AgentStatus[];
  userRequest: string;
  currentSpeaker: string | null;
  startSession: (userRequest: string, roles?: string[]) => Promise<void>;
  stopSession: () => Promise<void>;
  pauseSession: () => Promise<void>;
  resumeSession: () => Promise<void>;
  sendMessage: (content: string, mentions?: string[]) => void;
  interrupt: () => void;
  clearError: () => void;
}

/* ===== 模块级单例：跨组件挂载/卸载保持 WS 连接 ===== */
let wsClient: CollabV2WsClient | null = null;
let heartbeat: ReturnType<typeof setInterval> | null = null;
let listenersBound = false;

function teardownWs() {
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
    if (d.agents?.length) s.setAgents(d.agents);
    s.setCurrentSpeaker(d.current_speaker);
    if (d.user_request) s.setUserRequest(d.user_request);
  });

  wsClient.on("error", (data) => {
    store().setError((data as { error: string }).error);
  });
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
      collabV2Api.getMessages(sessionId).then((data) => {
        if (data?.messages?.length) {
          useCollabStore.getState().setMessages(data.messages);
        }
      }).catch(() => {});
      collabV2Api.getSession(sessionId).then((data) => {
        if (data) {
          const s = useCollabStore.getState();
          s.setStatus(data.status as SessionStatus);
          if (data.agents) s.setAgents(data.agents);
          s.setCurrentSpeaker(data.current_speaker);
        }
      }).catch(() => {});
    }
  }, [sessionId]);

  // 卸载时断开 WS
  useEffect(() => {
    return () => teardownWs();
  }, []);

  const startSession = useCallback(async (request: string, roles?: string[]) => {
    const s = useCollabStore.getState();
    s.setIsLoading(true);
    s.setError(null);
    s.setMessages([]);
    s.setAgents([]);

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
      await collabV2Api.pauseSession(sid);
      useCollabStore.getState().setStatus("paused");
    } catch (e: any) {
      useCollabStore.getState().setError(e.message);
    }
  }, []);

  const resumeSession = useCallback(async () => {
    const sid = useCollabStore.getState().sessionId;
    if (!sid) return;
    try {
      await collabV2Api.resumeSession(sid);
      useCollabStore.getState().setStatus("running");
    } catch (e: any) {
      useCollabStore.getState().setError(e.message);
    }
  }, []);

  const sendMessage = useCallback((content: string, mentions: string[] = []) => {
    wsClient?.sendUserMessage(content, mentions);
  }, []);

  const interrupt = useCallback(() => {
    wsClient?.interrupt();
  }, []);

  const clearError = useCallback(() => {
    useCollabStore.getState().clearError();
  }, []);

  return {
    sessionId,
    status,
    isRunning: status === "running",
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
  };
}

/**
 * 完整体多智能体协作 v2 - React Hook
 *
 * 管理协作会话状态、WebSocket 连接、消息列表、Agent 状态。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  collabV2Api,
  CollabV2WsClient,
  type AgentStatus,
  type CollabMessage,
  type SessionStatus,
  type SessionStatusData,
} from "../lib/collabV2Api";

export interface UseCollabV2Return {
  // 会话状态
  sessionId: string | null;
  status: SessionStatus | null;
  isRunning: boolean;
  isLoading: boolean;
  error: string | null;

  // 数据
  messages: CollabMessage[];
  agents: AgentStatus[];
  userRequest: string;
  currentSpeaker: string | null;

  // 操作
  startSession: (userRequest: string, roles?: string[]) => Promise<void>;
  stopSession: () => Promise<void>;
  pauseSession: () => Promise<void>;
  resumeSession: () => Promise<void>;
  sendMessage: (content: string, mentions?: string[]) => void;
  interrupt: () => void;
  clearError: () => void;
}

export function useCollabV2(): UseCollabV2Return {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [status, setStatus] = useState<SessionStatus | null>(null);
  const [messages, setMessages] = useState<CollabMessage[]>([]);
  const [agents, setAgents] = useState<AgentStatus[]>([]);
  const [userRequest, setUserRequest] = useState("");
  const [currentSpeaker, setCurrentSpeaker] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const wsClientRef = useRef<CollabV2WsClient | null>(null);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  // 滚动到底部
  const scrollToBottom = useCallback(() => {
    setTimeout(() => {
      messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }, 100);
  }, []);

  // 设置 WebSocket 监听
  const setupWsListeners = useCallback((client: CollabV2WsClient) => {
    client.on("connected", () => {
      console.log("[collab-v2] Connected to session");
    });

    client.on("message", (msg: CollabMessage) => {
      setMessages((prev) => {
        // 避免重复消息
        if (prev.some((m) => m.msg_id === msg.msg_id)) {
          return prev;
        }
        return [...prev, msg];
      });
      scrollToBottom();
    });

    client.on("message_history", (data: { messages: CollabMessage[] }) => {
      setMessages(data.messages || []);
      scrollToBottom();
    });

    client.on("agent_state", (data: { agent_id: string; state: string; action: string | null }) => {
      setAgents((prev) =>
        prev.map((a) =>
          a.agent_id === data.agent_id
            ? { ...a, state: data.state as AgentStatus["state"], current_action: data.action }
            : a
        )
      );
    });

    client.on("session_state", (data: SessionStatusData) => {
      setStatus(data.status);
      setAgents(data.agents || []);
      setCurrentSpeaker(data.current_speaker);
      setUserRequest(data.user_request);
    });

    client.on("error", (data: { error: string }) => {
      setError(data.error);
    });
  }, [scrollToBottom]);

  // 启动会话
  const startSession = useCallback(async (request: string, roles?: string[]) => {
    setIsLoading(true);
    setError(null);
    setMessages([]);
    setAgents([]);

    try {
      const result = await collabV2Api.createSession(request, roles);
      setSessionId(result.session_id);
      setStatus(result.status as SessionStatus);
      setAgents(result.agents);
      setUserRequest(request);

      // 连接 WebSocket
      const client = new CollabV2WsClient(result.session_id);
      wsClientRef.current = client;
      setupWsListeners(client);
      client.connect();

      // 开始心跳
      const heartbeat = setInterval(() => client.ping(), 30000);
      (client as any)._heartbeat = heartbeat;
    } catch (e: any) {
      setError(e.message || "Failed to start session");
    } finally {
      setIsLoading(false);
    }
  }, [setupWsListeners]);

  // 停止会话
  const stopSession = useCallback(async () => {
    if (!sessionId) return;
    try {
      await collabV2Api.stopSession(sessionId);
      setStatus("stopped");
    } catch (e: any) {
      setError(e.message);
    }
  }, [sessionId]);

  // 暂停会话
  const pauseSession = useCallback(async () => {
    if (!sessionId) return;
    try {
      await collabV2Api.pauseSession(sessionId);
      setStatus("paused");
    } catch (e: any) {
      setError(e.message);
    }
  }, [sessionId]);

  // 恢复会话
  const resumeSession = useCallback(async () => {
    if (!sessionId) return;
    try {
      await collabV2Api.resumeSession(sessionId);
      setStatus("running");
    } catch (e: any) {
      setError(e.message);
    }
  }, [sessionId]);

  // 发送消息
  const sendMessage = useCallback((content: string, mentions: string[] = []) => {
    wsClientRef.current?.sendUserMessage(content, mentions);
  }, []);

  // 打断
  const interrupt = useCallback(() => {
    wsClientRef.current?.interrupt();
  }, []);

  // 清除错误
  const clearError = useCallback(() => setError(null), []);

  // 清理
  useEffect(() => {
    return () => {
      if (wsClientRef.current) {
        const heartbeat = (wsClientRef.current as any)._heartbeat;
        if (heartbeat) clearInterval(heartbeat);
        wsClientRef.current.disconnect();
      }
    };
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

/**
 * 完整体多智能体协作 v2 - API 封装
 *
 * 提供 REST + WebSocket 接口封装：
 * - 创建/停止/暂停/恢复协作会话
 * - 发送用户消息
 * - 获取消息/Agent 列表
 * - WebSocket 实时消息推送
 */

import { getJson, postJson, delJson } from "./api";

// ============================================================================
// 类型定义
// ============================================================================

export type AgentState = "idle" | "thinking" | "typing" | "working" | "waiting";

export type MessageType = "text" | "tool_call" | "tool_result" | "system" | "human" | "summary";

export type SenderType = "agent" | "human" | "system";

export type SessionStatus = "running" | "pausing" | "paused" | "completed" | "stopped" | "failed";
export type PendingApprovals = Record<string, { task?: string | null; tool_call?: Record<string, unknown>; resolution_state?: "resolving" | "outcome_unknown"; decision?: string }>;

export interface AgentStatus {
  agent_id: string;
  name: string;
  avatar: string;
  color: string;
  role: string;
  state: AgentState;
  current_action: string | null;
  speech_count: number;
  last_active_at: number;
}

export interface CollabMessage {
  msg_id: string;
  session_id: string;
  timestamp: number;
  sender_type: SenderType;
  sender_id: string;
  sender_name: string;
  sender_avatar: string;
  sender_color: string;
  content: string;
  msg_type: MessageType;
  metadata: Record<string, any>;
  status: string;
}

export interface SessionStatusData {
  session_id: string;
  status: SessionStatus;
  user_request: string;
  created_at: number;
  completed_at: number | null;
  message_count: number;
  agent_count: number;
  total_speeches: number;
  current_speaker: string | null;
  waiting_count: number;
  agents: AgentStatus[];
  task_acceptance?: { status: string };
  interrupted?: boolean;
  pending_approvals?: PendingApprovals;
}

export interface CollabArtifact { path: string; name: string; size: number; sha256: string; sources?: string[] }
export interface CollabArtifactPreview { path: string; sha256: string; content: string; binary: boolean; truncated: boolean }

export interface HistoryItem {
  session_id: string;
  user_request: string;
  status: SessionStatus;
  created_at: number;
  completed_at: number | null;
  message_count: number;
}

// ============================================================================
// WebSocket 事件类型
// ============================================================================

export type WSEventType =
  | "connected"
  | "message"
  | "agent_state"
  | "tool_call_start"
  | "tool_call_end"
  | "speaking"
  | "speech_end"
  | "session_state"
  | "message_history"
  | "connection"
  | "pong"
  | "error";

export interface WSEvent {
  type: WSEventType;
  data: any;
  timestamp: number;
}

const BASE = "/api/collab/v2";

export const collabV2Api = {
  // 会话管理
  createSession: (userRequest: string, roles?: string[], config?: Record<string, unknown>) =>
    postJson<{ session_id: string; status: string; agents: AgentStatus[] }>(`${BASE}/sessions`, {
      user_request: userRequest, roles, config,
    }),

  listSessions: () =>
    getJson<SessionStatusData[]>(`${BASE}/sessions`),

  getSession: (sessionId: string) =>
    getJson<SessionStatusData>(`${BASE}/sessions/${sessionId}`),

  deleteSession: (sessionId: string) =>
    delJson<{ deleted: boolean }>(`${BASE}/sessions/${sessionId}`),

  stopSession: (sessionId: string) =>
    postJson<SessionStatusData>(`${BASE}/sessions/${sessionId}/stop`, {}),

  pauseSession: (sessionId: string) =>
    postJson<SessionStatusData>(`${BASE}/sessions/${sessionId}/pause`, {}),

  resumeSession: (sessionId: string) =>
    postJson<SessionStatusData>(`${BASE}/sessions/${sessionId}/resume`, {}),

  resolveApproval: (sessionId: string, agentId: string, decision: "approve" | "reject") =>
    postJson<SessionStatusData>(`${BASE}/sessions/${sessionId}/approval`, { agent_id: agentId, decision }),

  interruptSession: (sessionId: string) =>
    postJson<{ interrupted: boolean }>(`${BASE}/sessions/${sessionId}/interrupt`, {}),

  // 消息
  sendMessage: (sessionId: string, content: string, mentions?: string[], clientMessageId?: string) =>
    postJson<CollabMessage>(`${BASE}/sessions/${sessionId}/messages`, { content, mentions, client_message_id: clientMessageId }),

  getMessages: (sessionId: string, limit = 50, offset = 0) =>
    getJson<{ messages: CollabMessage[]; total: number }>(
      `${BASE}/sessions/${sessionId}/messages?limit=${limit}&offset=${offset}`
    ),

  // Agent
  getAgents: (sessionId: string) =>
    getJson<AgentStatus[]>(`${BASE}/sessions/${sessionId}/agents`),

  getAgent: (sessionId: string, agentId: string) =>
    getJson<unknown>(`${BASE}/sessions/${sessionId}/agents/${agentId}`),

  // 历史
  listHistory: () =>
    getJson<HistoryItem[]>(`${BASE}/history`),

  getHistory: (sessionId: string) =>
    getJson<unknown>(`${BASE}/history/${sessionId}`),

  restoreHistory: (sessionId: string) =>
    postJson<SessionStatusData>(`${BASE}/history/${sessionId}/restore`, {}),

  getArtifacts: (sessionId: string) => getJson<CollabArtifact[]>(`${BASE}/sessions/${sessionId}/artifacts`),
  inspectArtifact: (sessionId: string, path: string) => getJson<CollabArtifactPreview>(`${BASE}/sessions/${sessionId}/artifact?path=${encodeURIComponent(path)}`),
  acceptSession: (sessionId: string, artifacts: Record<string, string>, messageId?: string) =>
    postJson<SessionStatusData>(`${BASE}/sessions/${sessionId}/acceptance`, { artifacts, message_id: messageId }),
};

// ============================================================================
// WebSocket 客户端
// ============================================================================

type CollabV2Data = Record<string, unknown>;

export class CollabV2WsClient {
  private ws: WebSocket | null = null;
  private listeners: Map<WSEventType, Set<(data: CollabV2Data) => void>> = new Map();
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 5;
  private manuallyClosed = false;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private pongWatchdog: ReturnType<typeof setTimeout> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  sessionId: string;

  constructor(sessionId: string) {
    this.sessionId = sessionId;
  }

  connect(): void {
    this.manuallyClosed = false;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${window.location.host}${BASE}/ws?session_id=${this.sessionId}`;
    this.ws = new WebSocket(wsUrl);

    this.ws.onopen = () => {
      this.reconnectAttempts = 0;
      this.emit("connection", { connected: true });
      this.startHeartbeat();
    };

    this.ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data) as { type: WSEventType; data?: CollabV2Data };
        if (msg.type === "pong") {
          this.clearPongWatchdog();
          return;
        }
        this.emit(msg.type, msg.data ?? {});
      } catch (e) {
        console.error("[collab-v2] Failed to parse WS message:", e);
      }
    };

    this.ws.onclose = () => {
      this.stopHeartbeat();
      this.clearPongWatchdog();
      if (!this.manuallyClosed) this.emit("connection", { connected: false });
      if (!this.manuallyClosed) this.tryReconnect();
    };

    this.ws.onerror = (error) => {
      console.error("[collab-v2] WebSocket error:", error);
    };
  }

  private startHeartbeat(): void {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      this.ping();
      this.armPongWatchdog();
    }, 30000);
  }

  private stopHeartbeat(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  /** 10s 未收到 pong → 主动 close 触发重连（服务端半挂检测） */
  private armPongWatchdog(): void {
    this.clearPongWatchdog();
    this.pongWatchdog = setTimeout(() => {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) {
        try { this.ws.close(); } catch { /* ignore */ }
      }
    }, 10000);
  }

  private clearPongWatchdog(): void {
    if (this.pongWatchdog) {
      clearTimeout(this.pongWatchdog);
      this.pongWatchdog = null;
    }
  }

  private tryReconnect(): void {
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.error("[collab-v2] Max reconnect attempts reached");
      return;
    }
    this.reconnectAttempts++;
    const delay = Math.min(1000 * Math.pow(2, this.reconnectAttempts), 10000);
    this.reconnectTimer = setTimeout(() => { this.reconnectTimer = null; if (!this.manuallyClosed) this.connect(); }, delay);
  }

  on<T = CollabV2Data>(eventType: WSEventType, callback: (data: T) => void): () => void {
    if (!this.listeners.has(eventType)) {
      this.listeners.set(eventType, new Set());
    }
    // 上游按事件类型收窄 payload，运行时由服务端保证结构
    const cb = callback as unknown as (data: CollabV2Data) => void;
    this.listeners.get(eventType)!.add(cb);
    return () => this.listeners.get(eventType)?.delete(cb);
  }

  private emit(eventType: WSEventType, data: CollabV2Data): void {
    this.listeners.get(eventType)?.forEach((cb) => cb(data));
  }

  send(type: string, data: Record<string, unknown> = {}): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type, ...data }));
    }
  }

  sendUserMessage(content: string, mentions: string[] = []): void {
    this.send("user_message", { content, mentions });
  }

  stop(): void {
    this.send("stop");
  }

  pause(): void {
    this.send("pause");
  }

  resume(): void {
    this.send("resume");
  }

  interrupt(): void {
    this.send("interrupt");
  }

  ping(): void {
    this.send("ping");
  }

  disconnect(): void {
    this.manuallyClosed = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this.stopHeartbeat();
    this.clearPongWatchdog();
    this.ws?.close();
    this.ws = null;
    this.listeners.clear();
  }
}

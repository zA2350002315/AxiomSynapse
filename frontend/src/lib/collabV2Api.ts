/**
 * 完整体多智能体协作 v2 - API 封装
 *
 * 提供 REST + WebSocket 接口封装：
 * - 创建/停止/暂停/恢复协作会话
 * - 发送用户消息
 * - 获取消息/Agent 列表
 * - WebSocket 实时消息推送
 */

// ============================================================================
// 类型定义
// ============================================================================

export type AgentState = "idle" | "thinking" | "typing" | "working" | "waiting";

export type MessageType = "text" | "tool_call" | "tool_result" | "system" | "human" | "summary";

export type SenderType = "agent" | "human" | "system";

export type SessionStatus = "running" | "paused" | "completed" | "stopped" | "failed";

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
}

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
  | "pong"
  | "error";

export interface WSEvent {
  type: WSEventType;
  data: any;
  timestamp: number;
}

// ============================================================================
// API 响应类型
// ============================================================================

interface ApiResponse<T> {
  ok: boolean;
  request_id: string;
  data?: T;
  error?: string;
  error_code?: string;
}

// ============================================================================
// REST API 封装
// ============================================================================

const BASE = "/api/collab/v2";

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const json = (await res.json()) as ApiResponse<T>;
  if (!json.ok) {
    throw new Error(json.error || json.error_code || "Request failed");
  }
  return json.data as T;
}

export const collabV2Api = {
  // 会话管理
  createSession: (userRequest: string, roles?: string[], config?: Record<string, any>) =>
    request<{ session_id: string; status: string; agents: AgentStatus[] }>(`${BASE}/sessions`, {
      method: "POST",
      body: JSON.stringify({ user_request: userRequest, roles, config }),
    }),

  listSessions: () =>
    request<SessionStatusData[]>(`${BASE}/sessions`),

  getSession: (sessionId: string) =>
    request<SessionStatusData>(`${BASE}/sessions/${sessionId}`),

  deleteSession: (sessionId: string) =>
    request<{ deleted: boolean }>(`${BASE}/sessions/${sessionId}`, { method: "DELETE" }),

  stopSession: (sessionId: string) =>
    request<SessionStatusData>(`${BASE}/sessions/${sessionId}/stop`, { method: "POST" }),

  pauseSession: (sessionId: string) =>
    request<SessionStatusData>(`${BASE}/sessions/${sessionId}/pause`, { method: "POST" }),

  resumeSession: (sessionId: string) =>
    request<SessionStatusData>(`${BASE}/sessions/${sessionId}/resume`, { method: "POST" }),

  interruptSession: (sessionId: string) =>
    request<{ interrupted: boolean }>(`${BASE}/sessions/${sessionId}/interrupt`, { method: "POST" }),

  // 消息
  sendMessage: (sessionId: string, content: string, mentions?: string[]) =>
    request<CollabMessage>(`${BASE}/sessions/${sessionId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content, mentions }),
    }),

  getMessages: (sessionId: string, limit = 50, offset = 0) =>
    request<{ messages: CollabMessage[]; total: number }>(
      `${BASE}/sessions/${sessionId}/messages?limit=${limit}&offset=${offset}`
    ),

  // Agent
  getAgents: (sessionId: string) =>
    request<AgentStatus[]>(`${BASE}/sessions/${sessionId}/agents`),

  getAgent: (sessionId: string, agentId: string) =>
    request<any>(`${BASE}/sessions/${sessionId}/agents/${agentId}`),

  // 历史
  listHistory: () =>
    request<HistoryItem[]>(`${BASE}/history`),

  getHistory: (sessionId: string) =>
    request<any>(`${BASE}/history/${sessionId}`),
};

// ============================================================================
// WebSocket 客户端
// ============================================================================

export class CollabV2WsClient {
  private ws: WebSocket | null = null;
  private listeners: Map<WSEventType, Set<(data: any) => void>> = new Map();
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 5;
  private manuallyClosed = false;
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
    };

    this.ws.onmessage = (event) => {
      try {
        const msg: WSEvent = JSON.parse(event.data);
        this.emit(msg.type, msg.data);
      } catch (e) {
        console.error("[collab-v2] Failed to parse WS message:", e);
      }
    };

    this.ws.onclose = () => {
      if (!this.manuallyClosed) this.tryReconnect();
    };

    this.ws.onerror = (error) => {
      console.error("[collab-v2] WebSocket error:", error);
    };
  }

  private tryReconnect(): void {
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.error("[collab-v2] Max reconnect attempts reached");
      return;
    }
    this.reconnectAttempts++;
    const delay = Math.min(1000 * Math.pow(2, this.reconnectAttempts), 10000);
    setTimeout(() => this.connect(), delay);
  }

  on(eventType: WSEventType, callback: (data: any) => void): () => void {
    if (!this.listeners.has(eventType)) {
      this.listeners.set(eventType, new Set());
    }
    this.listeners.get(eventType)!.add(callback);
    return () => this.listeners.get(eventType)?.delete(callback);
  }

  private emit(eventType: WSEventType, data: any): void {
    this.listeners.get(eventType)?.forEach((cb) => cb(data));
  }

  send(type: string, data: any = {}): void {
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
    this.ws?.close();
    this.ws = null;
    this.listeners.clear();
  }
}

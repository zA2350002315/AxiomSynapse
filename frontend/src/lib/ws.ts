/* ================= WebSocket 全局事件总线 =================
   ws://127.0.0.1:8765/ws
   服务端主动推送：logs / hitl / agent / sessions / settings / custom
   客户端消息：subscribe / unsubscribe / broadcast / stop / hitl_decision / ping
   自动重连 + 心跳 + 事件订阅 + 重连后自动重新订阅。 */

export type WsEventHandler = (data: any) => void;

type ListenerEntry = { id: number; handler: WsEventHandler };

class WsClient {
  private ws: WebSocket | null = null;
  private url: string;
  private listeners: Map<string, Set<ListenerEntry>> = new Map();
  private nextId = 1;
  private reconnectDelay = 1000;
  private maxReconnectDelay = 30000;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private manuallyClosed = false;
  public connected = false;
  public connId: string | null = null;

  constructor(url?: string) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    this.url = url || `${proto}//${window.location.host}/ws`;
  }

  connect() {
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    this.manuallyClosed = false;
    try {
      this.ws = new WebSocket(this.url);
    } catch {
      this.scheduleReconnect();
      return;
    }

    this.ws.onopen = () => {
      this.connected = true;
      this.reconnectDelay = 1000;
      this.startHeartbeat();
      this.emit("connected", {});
      // 重连后重新订阅所有已注册的 topic（除内置事件外）
      this.resubscribeAll();
    };

    this.ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        const type = msg.type || "unknown";
        if (type === "connected") {
          this.connId = msg.conn_id || null;
        }
        this.emit(type, msg.data || msg);
      } catch {
        /* ignore malformed frames */
      }
    };

    this.ws.onclose = () => {
      this.connected = false;
      this.connId = null;
      this.stopHeartbeat();
      this.emit("disconnected", {});
      if (!this.manuallyClosed) {
        this.scheduleReconnect();
      }
    };

    this.ws.onerror = () => {
      /* onclose will handle reconnect */
    };
  }

  disconnect() {
    this.manuallyClosed = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.stopHeartbeat();
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }

  send(message: Record<string, unknown>) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(message));
    }
  }

  /** 订阅服务端推送事件类型（logs / hitl / agent / sessions / settings / custom） */
  on(eventType: string, handler: WsEventHandler): () => void {
    if (!this.listeners.has(eventType)) {
      this.listeners.set(eventType, new Set());
    }
    const entry: ListenerEntry = { id: this.nextId++, handler };
    this.listeners.get(eventType)!.add(entry);
    // 自动发送订阅（除了内置事件）
    if (!["connected", "disconnected"].includes(eventType)) {
      this.send({ type: "subscribe", topic: eventType });
    }
    return () => {
      const set = this.listeners.get(eventType);
      if (!set) return;
      set.delete(entry);
      // 本 topic 已无监听者：通知服务端退订，避免其继续空推（长生命周期 SPA 中
      // 组件反复挂载/卸载会让服务端累积大量无效订阅，2026-09-11）。
      // 同时摘除 map 键——重连后 resubscribeAll 不得把它重新订阅；
      // send 在断连期静默 no-op，重连时本就无此键，语义一致。
      if (set.size === 0) {
        this.listeners.delete(eventType);
        if (!["connected", "disconnected"].includes(eventType)) {
          this.send({ type: "unsubscribe", topic: eventType });
        }
      }
    };
  }

  /** 重连后重新发送所有已注册 topic 的订阅消息 */
  private resubscribeAll() {
    for (const topic of this.listeners.keys()) {
      if (["connected", "disconnected"].includes(topic)) continue;
      this.send({ type: "subscribe", topic });
    }
  }

  /** 多标签页同步：广播事件给其他连接 */
  broadcast(topic: string, data: Record<string, unknown>) {
    this.send({ type: "broadcast", topic, data });
  }

  /** 停止指定 thread 的 agent */
  stopAgent(threadId: string) {
    this.send({ type: "stop", thread_id: threadId });
  }

  /** 提交 HITL 审批决定 */
  submitHitl(threadId: string, decision: "approve" | "reject", note?: string) {
    this.send({ type: "hitl_decision", thread_id: threadId, decision, note: note || "" });
  }

  private emit(eventType: string, data: any) {
    this.listeners.get(eventType)?.forEach((entry) => {
      try {
        entry.handler(data);
      } catch {
        /* listener error 不影响其他 */
      }
    });
  }

  private startHeartbeat() {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      this.send({ type: "ping" });
    }, 30000);
  }

  private stopHeartbeat() {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  private scheduleReconnect() {
    if (this.manuallyClosed || this.reconnectTimer) return;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, this.reconnectDelay);
    this.reconnectDelay = Math.min(this.reconnectDelay * 2, this.maxReconnectDelay);
  }
}

/** 全局单例 */
export const ws = new WsClient();

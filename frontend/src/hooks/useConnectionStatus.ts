import { useEffect, useState, useCallback } from "react";

/**
 * 后端连接状态监控：轮询 /api/health，断开时禁用发送并提示，重连后自动恢复。
 * 解决后端重启期间前端发消息失败的问题。
 * 重连成功后触发 reconnect 事件，通知组件恢复状态。
 */
export type ConnStatus = "connected" | "disconnected" | "checking";

let _lastStatus: ConnStatus = "connected";
const _listeners = new Set<(s: ConnStatus) => void>();
const _reconnectListeners = new Set<() => void>();

function _setStatus(s: ConnStatus) {
  if (_lastStatus === s) return;
  const wasDisconnected = _lastStatus === "disconnected" || _lastStatus === "checking";
  _lastStatus = s;
  _listeners.forEach((fn) => fn(s));
  // 从断开恢复到连接时，触发重连成功事件
  if (wasDisconnected && s === "connected") {
    _reconnectListeners.forEach((fn) => {
      try { fn(); } catch { /* ignore */ }
    });
  }
}

let _consecutiveFailures = 0;

async function _checkHealth(): Promise<boolean> {
  try {
    const r = await fetch("/api/health", {
      signal: AbortSignal.timeout(8000),
      cache: "no-store",
    });
    // HTTP 429 表示后端在线但触发限流，不应误报为「后端正在重启」
    return r.ok || r.status === 429;
  } catch {
    return false;
  }
}

function _applyHealthResult(ok: boolean) {
  if (ok) {
    _consecutiveFailures = 0;
    _setStatus("connected");
    return;
  }
  _consecutiveFailures += 1;
  if (_consecutiveFailures >= 2) {
    _setStatus("disconnected");
  }
}

// 全局单例轮询：只启动一个定时器，所有组件共享状态
let _poller: ReturnType<typeof setInterval> | null = null;
function _ensurePoller() {
  if (_poller) return;
  _poller = setInterval(async () => {
    const ok = await _checkHealth();
    _applyHealthResult(ok);
  }, 5000);
}

/** 监听重连成功事件，返回取消函数 */
export function onReconnected(fn: () => void): () => void {
  _reconnectListeners.add(fn);
  return () => _reconnectListeners.delete(fn);
}

export function useConnectionStatus(): {
  status: ConnStatus;
  isConnected: boolean;
  reconnect: () => Promise<boolean>;
} {
  const [status, setStatus] = useState<ConnStatus>(_lastStatus);

  useEffect(() => {
    _ensurePoller();
    const fn = (s: ConnStatus) => setStatus(s);
    _listeners.add(fn);
    // 立即检查一次
    _checkHealth().then(_applyHealthResult);
    return () => {
      _listeners.delete(fn);
    };
  }, []);

  // 重连事件只在全局 _setStatus 中触发一次（disconnected/checking → connected
  // 的边沿）。此处曾重复触发，导致 ChatArea 的 hydrate/loadForThread/清 busy
  // 在后端重启恢复后执行两遍（2026-09-11 去重修复）。

  const reconnect = useCallback(async () => {
    setStatus("checking");
    const ok = await _checkHealth();
    if (ok) {
      _consecutiveFailures = 0;
      _setStatus("connected");
    } else {
      _consecutiveFailures = 2;
      _setStatus("disconnected");
    }
    return ok;
  }, []);

  return { status, isConnected: status === "connected", reconnect };
}

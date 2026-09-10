import { useEffect, useState, useCallback } from "react";

/**
 * 后端连接状态监控：轮询 /api/health，断开时禁用发送并提示，重连后自动恢复。
 * 解决后端重启期间前端发消息失败的问题。
 */
export type ConnStatus = "connected" | "disconnected" | "checking";

let _lastStatus: ConnStatus = "connected";
const _listeners = new Set<(s: ConnStatus) => void>();

function _setStatus(s: ConnStatus) {
  if (_lastStatus === s) return;
  _lastStatus = s;
  _listeners.forEach((fn) => fn(s));
}

async function _checkHealth(): Promise<boolean> {
  try {
    const r = await fetch("/api/health", { signal: AbortSignal.timeout(4000) });
    return r.ok;
  } catch {
    return false;
  }
}

// 全局单例轮询：只启动一个定时器，所有组件共享状态
let _poller: ReturnType<typeof setInterval> | null = null;
function _ensurePoller() {
  if (_poller) return;
  _poller = setInterval(async () => {
    const ok = await _checkHealth();
    _setStatus(ok ? "connected" : "disconnected");
  }, 5000);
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
    _checkHealth().then((ok) => _setStatus(ok ? "connected" : "disconnected"));
    return () => {
      _listeners.delete(fn);
    };
  }, []);

  const reconnect = useCallback(async () => {
    setStatus("checking");
    const ok = await _checkHealth();
    _setStatus(ok ? "connected" : "disconnected");
    return ok;
  }, []);

  return { status, isConnected: status === "connected", reconnect };
}

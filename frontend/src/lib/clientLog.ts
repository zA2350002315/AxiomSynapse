/* 前端未捕获错误回传后端 /api/client-log（fire-and-forget）。
   设计要点：
   - 失败静默：上报本身绝不再抛错（避免与 ErrorBar 形成递归）；
   - 节流：相同消息 30s 内只发一次，防止错误风暴；
   - 限量：单条消息/堆栈截断，避免大包。 */

type ClientError = {
  level?: string;
  message: string;
  stack?: string;
  url?: string;
  line?: number;
  col?: number;
};

const _recent = new Map<string, number>();
const DEDUP_MS = 30_000;
let _inFlight = 0;
const MAX_IN_FLIGHT = 4;

export function isResizeObserverNotification(message: string): boolean {
  return message === "ResizeObserver loop completed with undelivered notifications."
    || message === "ResizeObserver loop limit exceeded";
}

export function reportClientError(e: ClientError): void {
  const message = (e.message || "").trim();
  if (!message) return;
  const level = e.level || "error";
  const key = `${level}:${message.slice(0, 160)}`;
  const now = Date.now();
  const last = _recent.get(key);
  if (last !== undefined && now - last < DEDUP_MS) return;
  _recent.set(key, now);
  if (_recent.size > 200) {
    const drop = _recent.size - 200;
    let i = 0;
    for (const k of _recent.keys()) {
      if (i++ >= drop) break;
      _recent.delete(k);
    }
  }
  if (_inFlight >= MAX_IN_FLIGHT) return;
  _inFlight++;
  const payload = JSON.stringify({
    level,
    message: message.slice(0, 1000),
    stack: (e.stack || "").slice(0, 2000),
    url: (e.url || "").slice(0, 300),
    line: e.line,
    col: e.col,
  });
  // keepalive：页面卸载/跳转时也尽量把错误发出去
  try {
    void fetch("/api/client-log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: payload,
      keepalive: true,
    })
      .catch(() => {})
      .finally(() => { _inFlight--; });
  } catch {
    _inFlight--;
  }
}

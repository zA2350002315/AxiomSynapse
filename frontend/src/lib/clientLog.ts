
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

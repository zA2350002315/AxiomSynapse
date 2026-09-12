/* 前端版本探测：定期拉取 index.html，比对其中引用的主 bundle 文件名，
   若与当前已加载的不同，说明后端已部署新版本 → 提示用户刷新（避免长期跑旧 JS）。
   纯前端实现，不依赖后端版本接口；轮询走 cache-bust，不会被浏览器缓存。 */

const listeners = new Set<() => void>();
let timer: ReturnType<typeof setInterval> | null = null;
let notified = false;

function currentBundle(): string {
  const scripts = Array.from(document.querySelectorAll<HTMLScriptElement>("script"));
  const s = scripts.find((el) => /index-[\w-]+\.js/.test(el.src));
  return s ? (s.src.match(/index-[\w-]+\.js/)?.[0] || "") : "";
}

async function remoteBundle(): Promise<string> {
  const res = await fetch(`/?_vw=${Date.now()}`, {
    cache: "no-store",
    headers: { Accept: "text/html" },
  });
  if (!res.ok) return "";
  const html = await res.text();
  return html.match(/index-[\w-]+\.js/)?.[0] || "";
}

async function check() {
  if (notified) return;
  try {
    const cur = currentBundle();
    const remote = await remoteBundle();
    if (remote && cur && remote !== cur) {
      notified = true;
      listeners.forEach((fn) => { try { fn(); } catch { /* ignore */ } });
      stopWatch(); // 只提示一次
    }
  } catch {
    /* 后端抖动时静默，下轮再试 */
  }
}

export function startWatch(intervalMs = 60_000): void {
  if (timer !== null) return;
  void check();
  timer = setInterval(() => { void check(); }, intervalMs);
  // 页面重新获得焦点时立即查一次（用户切回标签常见于部署之后）
  document.addEventListener("visibilitychange", onVisible);
}

function onVisible() {
  if (document.visibilityState === "visible") void check();
}

export function stopWatch(): void {
  if (timer !== null) { clearInterval(timer); timer = null; }
  document.removeEventListener("visibilitychange", onVisible);
}

export function onUpdateAvailable(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

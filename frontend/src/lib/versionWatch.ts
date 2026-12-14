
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
  }
}

export function startWatch(intervalMs = 60_000): void {
  if (timer !== null) return;
  void check();
  timer = setInterval(() => { void check(); }, intervalMs);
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

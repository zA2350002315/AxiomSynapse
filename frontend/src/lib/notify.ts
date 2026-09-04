/** 长任务陪伴感（P1，2026-09-04）：页面在后台时完成/出错 → 标题闪烁 + 桌面通知。
    权限在首次发送时惰性申请；任何失败静默跳过，不影响主流程。 */
let flashTimer: number | null = null;
const ORIG_TITLE = typeof document !== "undefined" ? document.title : "";

export function requestNotifyPermission(): void {
  try {
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      void Notification.requestPermission();
    }
  } catch { /* 忽略 */ }
}

function flashTitle(tag: string) {
  if (flashTimer !== null) return;
  let on = false;
  flashTimer = window.setInterval(() => {
    on = !on;
    document.title = on ? tag : ORIG_TITLE;
  }, 900);
  const stop = () => {
    if (flashTimer !== null) { clearInterval(flashTimer); flashTimer = null; }
    document.title = ORIG_TITLE;
    window.removeEventListener("focus", stop);
  };
  window.addEventListener("focus", stop);
}

export function notify(kind: "done" | "error", text?: string): void {
  try {
    if (document.visibilityState !== "hidden") return;  // 前台可见就不打扰
    flashTitle(kind === "done" ? "🔔 新回复 — Synapse" : "⚠️ 出错了 — Synapse");
    if (typeof Notification !== "undefined" && Notification.permission === "granted") {
      const n = new Notification(kind === "done" ? "🌸 小E 回复完成" : "⚠️ 小E 出错了",
        { body: (text || "").slice(0, 60) || (kind === "done" ? "任务已结束" : "请查看详情") });
      n.onclick = () => { window.focus(); n.close(); };
    }
  } catch { /* 通知失败不影响主流程 */ }
}

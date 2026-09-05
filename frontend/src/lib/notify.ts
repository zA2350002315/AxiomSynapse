/** 长任务陪伴感（P1，2026-09-04）：页面在后台时完成/出错 → 标题闪烁 + 桌面通知。
    权限在首次发送时惰性申请；任何失败静默跳过，不影响主流程。
    kind：done=任务完成 / error=出错 / approval=收件箱新待审批（2026-09-05 统一接线）。 */
let flashTimer: number | null = null;
const ORIG_TITLE = typeof document !== "undefined" ? document.title : "";

const META: Record<string, { tag: string; title: string }> = {
  done: { tag: "🔔 新回复 — Synapse", title: "🌸 小E 回复完成" },
  error: { tag: "⚠️ 出错了 — Synapse", title: "⚠️ 小E 出错了" },
  approval: { tag: "⏸ 有待审批 — Synapse", title: "⏸ 小E 等你审批" },
};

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

export function notify(kind: "done" | "error" | "approval", text?: string): void {
  try {
    if (document.visibilityState !== "hidden") return;  // 前台可见就不打扰
    const meta = META[kind] || META.done;
    flashTitle(meta.tag);
    if (typeof Notification !== "undefined" && Notification.permission === "granted") {
      const n = new Notification(meta.title,
        { body: (text || "").slice(0, 60) || (kind === "done" ? "任务已结束" : kind === "approval" ? "有挂起的审批待处理" : "请查看详情") });
      n.onclick = () => { window.focus(); n.close(); };
    }
  } catch { /* 通知失败不影响主流程 */ }
}

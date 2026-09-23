/** 毫秒 → 人类可读（>1s 用秒） */
export function fmtMs(v: number): string {
  return v > 1000 ? (v / 1000).toFixed(1) + "s" : (Math.round(v) || 0) + "ms";
}

/** 相对本轮起点的秒数（轨迹行右侧 +N.Ns） */
export function relSec(ts: string, base: number): string {
  if (!base) return "0.0";
  return Math.max(0, (new Date(ts).getTime() - base) / 1000).toFixed(1);
}

export function hhmm(ts: number | string): string {
  return new Date(ts).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

export function hhmmss(ts: number | string): string {
  return new Date(ts).toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** 安全的 JSON 缩进串（用于审批卡 / 轨迹参数展示） */
export function prettyJson(v: unknown, space = 1): string {
  try {
    return JSON.stringify(v, null, space) ?? "";
  } catch {
    return String(v);
  }
}

/** 格式化时长：ms → 人类可读（与 usage.ts 旧实现同口径） */
export function fmtDuration(ms: number): string {
  if (ms < 1000) return ms + "ms";
  return (ms / 1000).toFixed(1) + "s";
}

/* ================= 跨会话成本累积（localStorage 持久） =================
   每轮对话结束（run_end）记一笔，提供「今日汇总」。纯前端、重启浏览器仍在，
   对接你最在意的「跨会话 / 今日成本监控」。 */

export interface CostEntry {
  ts: number;
  runKey: string;
  cost: number; // ¥
  tokens: number;
  model: string;
  cached?: number; // 缓存命中输入 token 数（若有）
}

const KEY = "synapse_cost_log";
const MAX = 800;

function load(): CostEntry[] {
  try {
    const raw = localStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as CostEntry[]) : [];
  } catch {
    return [];
  }
}

function save(log: CostEntry[]) {
  try {
    localStorage.setItem(KEY, JSON.stringify(log.slice(-MAX)));
  } catch {
    /* 隐私模式 / 配额满：忽略，内存态仍可用 */
  }
}

function isSameDay(a: number, b: number): boolean {
  const da = new Date(a);
  const db = new Date(b);
  return (
    da.getFullYear() === db.getFullYear() &&
    da.getMonth() === db.getMonth() &&
    da.getDate() === db.getDate()
  );
}

/** 今日（本地时区）累计成本 ¥ */
export function todayCost(): number {
  const now = Date.now();
  return load()
    .filter((e) => isSameDay(e.ts, now))
    .reduce((a, e) => a + e.cost, 0);
}

/** 某会话（threadId 前缀）累计成本 ¥ —— runKey 形如 `${threadId}:fin_${run}` */
export function sessionCost(threadId: string): number {
  if (!threadId) return 0;
  const prefix = threadId + ":";
  return load()
    .filter((e) => e.runKey.startsWith(prefix))
    .reduce((a, e) => a + e.cost, 0);
}

/** 记录一轮成本（按 runKey 去重）；返回是否新增了一笔 */
export function recordRun(
  runKey: string,
  cost: number,
  tokens: number,
  model: string,
  cached?: number,
): boolean {
  const log = load();
  if (log.some((e) => e.runKey === runKey)) return false;
  log.push({ ts: Date.now(), runKey, cost, tokens, model, ...(cached != null ? { cached } : {}) });
  save(log);
  return true;
}

/** 清空全部成本记录（设置面板「清除」时调用） */
export function clearCostLog(): void {
  save([]);
}

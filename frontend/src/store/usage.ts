import { create } from "zustand";
import { persist } from "zustand/middleware";

/* ================= 用量统计 Store =================
   按天记录每轮对话的 token 用量和响应时间，持久化 localStorage。
   数据来源：doTurn 完成后从 trace events 聚合本轮 usage。 */

export interface UsageRecord {
  /** 日期 YYYY-MM-DD */
  date: string;
  /** 时间戳（用于排序和去重） */
  ts: number;
  /** 模型 ID */
  model: string;
  /** 输入 token */
  promptTokens: number;
  /** 输出 token */
  completionTokens: number;
  /** 缓存命中 token */
  cacheHitTokens: number;
  /** 总 token */
  totalTokens: number;
  /** 响应时间（ms） */
  durationMs: number;
  /** 工具调用次数 */
  toolCalls: number;
}

export interface DailyStats {
  date: string;
  promptTokens: number;
  completionTokens: number;
  cacheHitTokens: number;
  totalTokens: number;
  turns: number;
  avgDurationMs: number;
  p95DurationMs: number;
}

export interface ModelBreakdown {
  model: string;
  totalTokens: number;
  promptTokens: number;
  completionTokens: number;
  turns: number;
  pct: number;
}

interface UsageState {
  records: UsageRecord[];
  /** 记录一轮用量 */
  record: (r: Omit<UsageRecord, "date" | "ts">) => void;
  /** 清空所有记录 */
  clear: () => void;
  /** 获取今日统计 */
  getToday: () => DailyStats;
  /** 获取最近 N 天统计 */
  getRecentDays: (days: number) => DailyStats[];
  /** 获取本周统计 */
  getWeek: () => DailyStats;
  /** 获取本月统计 */
  getMonth: () => DailyStats;
  /** 获取按模型分组（最近 N 天） */
  getModelBreakdown: (days: number) => ModelBreakdown[];
}

function todayStr(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function aggregate(records: UsageRecord[]): DailyStats {
  if (records.length === 0) {
    return { date: "", promptTokens: 0, completionTokens: 0, cacheHitTokens: 0, totalTokens: 0, turns: 0, avgDurationMs: 0, p95DurationMs: 0 };
  }
  const durations = records.map((r) => r.durationMs).sort((a, b) => a - b);
  const p95Idx = Math.floor(durations.length * 0.95);
  return {
    date: records[0].date,
    promptTokens: records.reduce((s, r) => s + r.promptTokens, 0),
    completionTokens: records.reduce((s, r) => s + r.completionTokens, 0),
    cacheHitTokens: records.reduce((s, r) => s + r.cacheHitTokens, 0),
    totalTokens: records.reduce((s, r) => s + r.totalTokens, 0),
    turns: records.length,
    avgDurationMs: Math.round(durations.reduce((s, d) => s + d, 0) / durations.length),
    p95DurationMs: durations[Math.min(p95Idx, durations.length - 1)] || 0,
  };
}

export const useUsage = create<UsageState>()(
  persist(
    (set, get) => ({
      records: [],

      record: (r) => {
        const rec: UsageRecord = { ...r, date: todayStr(), ts: Date.now() };
        set((s) => ({ records: [...s.records, rec].slice(-5000) }));
      },

      clear: () => set({ records: [] }),

      getToday: () => {
        const today = todayStr();
        return aggregate(get().records.filter((r) => r.date === today));
      },

      getRecentDays: (days) => {
        const now = Date.now();
        const cutoff = now - days * 24 * 60 * 60 * 1000;
        const filtered = get().records.filter((r) => r.ts >= cutoff);
        // 按天分组
        const byDate: Record<string, UsageRecord[]> = {};
        for (const r of filtered) {
          if (!byDate[r.date]) byDate[r.date] = [];
          byDate[r.date].push(r);
        }
        return Object.entries(byDate)
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([date, recs]) => ({ ...aggregate(recs), date }));
      },

      getWeek: () => {
        const now = new Date();
        const dayOfWeek = now.getDay() || 7; // 周日=0→7
        const monday = new Date(now);
        monday.setDate(now.getDate() - dayOfWeek + 1);
        monday.setHours(0, 0, 0, 0);
        const cutoff = monday.getTime();
        return aggregate(get().records.filter((r) => r.ts >= cutoff));
      },

      getMonth: () => {
        const now = new Date();
        const first = new Date(now.getFullYear(), now.getMonth(), 1);
        const cutoff = first.getTime();
        return aggregate(get().records.filter((r) => r.ts >= cutoff));
      },

      getModelBreakdown: (days) => {
        const now = Date.now();
        const cutoff = now - days * 24 * 60 * 60 * 1000;
        const filtered = get().records.filter((r) => r.ts >= cutoff);
        const byModel: Record<string, UsageRecord[]> = {};
        for (const r of filtered) {
          const m = r.model || "unknown";
          if (!byModel[m]) byModel[m] = [];
          byModel[m].push(r);
        }
        const total = filtered.reduce((s, r) => s + r.totalTokens, 0);
        return Object.entries(byModel)
          .map(([model, recs]) => ({
            model,
            totalTokens: recs.reduce((s, r) => s + r.totalTokens, 0),
            promptTokens: recs.reduce((s, r) => s + r.promptTokens, 0),
            completionTokens: recs.reduce((s, r) => s + r.completionTokens, 0),
            turns: recs.length,
            pct: total > 0 ? Math.round((recs.reduce((s, r) => s + r.totalTokens, 0) / total) * 100) : 0,
          }))
          .sort((a, b) => b.totalTokens - a.totalTokens);
      },
    }),
    {
      name: "synapse_usage_v1",
      version: 1,
    }
  )
);

/** 格式化 token 数：1000→1.0K，1000000→1.0M */
export function fmtTokens(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
  if (n >= 1_000) return (n / 1_000).toFixed(1) + "K";
  return String(n);
}

/** 格式化时长：ms→秒 */
export function fmtDuration(ms: number): string {
  if (ms < 1000) return ms + "ms";
  return (ms / 1000).toFixed(1) + "s";
}

/** 粗略成本估算（美元）：按 $0.0015/1K 输入、$0.006/1K 输出的通用均价 */
export function estimateCost(prompt: number, completion: number): number {
  return (prompt / 1000) * 0.0015 + (completion / 1000) * 0.006;
}

/* ================= 执行轨迹状态 =================
   后端 /api/trace 返回进程级全量事件（跨轮累积）。这里按 thread 过滤后整体覆盖，
   同时用指纹去重地把 node_end 里的工具调用抽进 toolBuffer（供消息 meta 行统计）。 */

import { create } from "zustand";
import { fetchTrace } from "../lib/api";
import type { TraceEvent, TraceTool } from "../types";

const POLL_MS = 1000; // 主通道已改为 SSE 推送（onTrace），轮询仅兜底非流式/异常路径

interface TraceState {
  events: TraceEvent[];
  /** 本轮起点（用于轨迹行的 +N.Ns 相对时间） */
  sendStart: number;
  toolBuffer: { tool: TraceTool; dur: number }[];
  collapsed: boolean;

  toggleCollapsed: () => void;
  markSendStart: () => void;
  loadForThread: (threadId: string | null) => Promise<void>;
  startPoll: (threadId: string) => void;
  stopPoll: (threadId: string) => Promise<void>;
  /** SSE 增量推送入口：按指纹去重后追加（不整体覆盖） */
  ingestTrace: (batch: TraceEvent[]) => void;
}

/** 已摄入事件指纹：避免轮询重复往 toolBuffer 里 push */
let seen = new Set<string>();
let timer: number | null = null;

function fingerprint(e: TraceEvent): string {
  return `${e.event}|${e.ts}|${e.node || ""}|${e.step ?? ""}`;
}

export const useTrace = create<TraceState>((set, get) => {
  /** 摄入一批（已按 thread 过滤的）事件 */
  const ingest = (cur: TraceEvent[]) => {
    const buf = [...get().toolBuffer];
    for (const e of cur) {
      const fp = fingerprint(e);
      if (seen.has(fp)) continue;
      seen.add(fp);
      if (e.event === "node_end" && e.tool) {
        buf.push({ tool: e.tool, dur: Math.round(e.duration_ms || 0) });
      }
    }
    set({ events: cur, toolBuffer: buf });
  };

  const pull = async (threadId: string) => {
    const d = await fetchTrace();
    ingest((d.events || []).filter((e) => e.thread_id === threadId));
  };

  /** SSE 增量推送：按指纹去重后追加到现有事件流（顺序由推送方保证） */
  const ingestTrace = (batch: TraceEvent[]) => {
    if (!batch.length) return;
    const buf = [...get().toolBuffer];
    const fresh: TraceEvent[] = [];
    for (const e of batch) {
      const fp = fingerprint(e);
      if (seen.has(fp)) continue;
      seen.add(fp);
      fresh.push(e);
      if (e.event === "node_end" && e.tool) {
        buf.push({ tool: e.tool, dur: Math.round(e.duration_ms || 0) });
      }
    }
    if (fresh.length) set({ events: [...get().events, ...fresh], toolBuffer: buf });
  };

  return {
    events: [],
    sendStart: 0,
    toolBuffer: [],
    collapsed: false,

    ingestTrace,
    toggleCollapsed: () => set((s) => ({ collapsed: !s.collapsed })),

    markSendStart: () => set({ sendStart: Date.now(), toolBuffer: [] }),

    /** 切换会话 / 刷新页面：重建该 thread 的历史轨迹（后端进程级留存） */
    loadForThread: async (threadId) => {
      seen = new Set();
      set({ events: [], toolBuffer: [] });
      if (!threadId) return;
      try {
        await pull(threadId);
      } catch {
        /* 保留空面板 */
      }
    },

    startPoll: (threadId) => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      timer = window.setInterval(() => void pull(threadId), POLL_MS);
    },

    /** 收尾：任务可能比轮询周期还快，停止前主动补拉一次最终快照 */
    stopPoll: async (threadId) => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      try {
        await pull(threadId);
      } catch {
        /* 保留现有快照 */
      }
    },
  };
});

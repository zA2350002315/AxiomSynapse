
import { create } from "zustand";
import { fetchTrace } from "../lib/api";
import type { TraceEvent, TraceTool } from "../types";

const POLL_MS = 2000; // 主通道已改为 SSE 推送（onTrace），轮询仅兜底非流式/异常路径，2s 兜底确保弱网/断流时仍有更新

interface TraceState {
  /** 当前轨迹归属会话（null = 未挂载目标会话） */
  activeThread: string | null;
  events: TraceEvent[];
  /** 本轮起点（用于轨迹行的 +N.Ns 相对时间） */
  sendStart: number;
  toolBuffer: { tool: TraceTool; dur: number }[];
  collapsed: boolean;
  /** 切换会话/加载历史时的 loading 态 */
  loading: boolean;

  toggleCollapsed: () => void;
  markSendStart: () => void;
  loadForThread: (threadId: string | null) => Promise<void>;
  startPoll: (threadId: string) => void;
  /** 收尾补拉；threadId 省略时用当前目标会话 */
  stopPoll: (threadId?: string) => Promise<void>;
  /** SSE 增量推送入口：按指纹去重后追加（不整体覆盖） */
  ingestTrace: (batch: TraceEvent[]) => void;
  /** 会话删除时回收其去重指纹桶，避免 seenByThread 只增不减 */
  clearThread: (threadId: string) => void;
}

/**
 * 已摄入事件指纹（**按会话隔离**）：避免轮询/SSE 重复往 toolBuffer 里 push。
 * 2026-09-11 修复：此前是模块级单一 Set，loadForThread 切会话时整体清空，
 * 与异步到达的旧会话 SSE 回调存在竞态（旧事件先入集 → 新会话同指纹被误过滤），
 * 且跨会话同指纹事件会互相误杀。改为 threadId → Set，切会话只重建本会话的桶，
 * 其他会话的去重能力不受影响。
 */
const seenByThread = new Map<string, Set<string>>();
let timer: number | null = null;

/** 指纹集合上限：长会话多轮会单调增长，超限后丢弃最老的一半（保留近期去重能力） */
const SEEN_MAX = 4000;

function seenBucket(tid: string | null | undefined): Set<string> {
  const key = tid || "__none__";
  let s = seenByThread.get(key);
  if (!s) {
    s = new Set();
    seenByThread.set(key, s);
  }
  return s;
}

function trimSeen(tid: string | null | undefined) {
  const key = tid || "__none__";
  const s = seenByThread.get(key);
  if (!s || s.size <= SEEN_MAX) return;
  const keep = Array.from(s).slice(-Math.floor(SEEN_MAX / 2));
  seenByThread.set(key, new Set(keep));
}

function fingerprint(e: TraceEvent): string {
  return `${e.event}|${e.ts}|${e.node || ""}|${e.step ?? ""}`;
}

export const useTrace = create<TraceState>((set, get) => {
  /** 摄入一批（已按 thread 过滤的）事件；tid 为指纹桶归属会话 */
  const ingest = (cur: TraceEvent[], tid: string) => {
    const previous = get().events;
    if (cur.length === previous.length && cur.every((event, index) => fingerprint(event) === fingerprint(previous[index]))) return;
    const seen = seenBucket(tid);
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
    trimSeen(tid);
  };

  /** 只保留归属当前目标会话的事件（后端 trace 是进程级全量，跨会话事件会串线） */
  const forActiveThread = (evs: TraceEvent[]) => {
    const tid = get().activeThread;
    if (!tid) return [];
    return evs.filter((e) => !e.thread_id || e.thread_id === tid);
  };

  const pull = async (threadId: string) => {
    const active = get().activeThread;
    if (threadId !== active) return;
    const d = await fetchTrace();
    if (get().activeThread !== threadId) return;
    ingest((d.events || []).filter((e) => e.thread_id === threadId), threadId);
  };

  /** SSE 增量推送：按指纹去重后追加到现有事件流（顺序由推送方保证） */
  const ingestTrace = (batch: TraceEvent[]) => {
    if (!batch.length) return;
    const tid = get().activeThread;
    const scoped = forActiveThread(batch);
    if (!scoped.length) return;
    const seen = seenBucket(tid);
    const buf = [...get().toolBuffer];
    const fresh: TraceEvent[] = [];
    for (const e of scoped) {
      const fp = fingerprint(e);
      if (seen.has(fp)) continue;
      seen.add(fp);
      fresh.push(e);
      if (e.event === "node_end" && e.tool) {
        buf.push({ tool: e.tool, dur: Math.round(e.duration_ms || 0) });
      }
    }
    if (fresh.length) set({ events: [...get().events, ...fresh], toolBuffer: buf });
    trimSeen(tid);
  };

  return {
    activeThread: null,
    events: [],
    sendStart: 0,
    toolBuffer: [],
    collapsed: false,
    loading: false,

    ingestTrace,
    clearThread: (threadId) => { seenByThread.delete(threadId); },
    toggleCollapsed: () => set((s) => ({ collapsed: !s.collapsed })),

    markSendStart: () => set({ sendStart: Date.now(), toolBuffer: [] }),

    /** 切换会话 / 刷新页面：重建该 thread 的历史轨迹（后端进程级留存） */
    loadForThread: async (threadId) => {
      set({ loading: true });
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      if (threadId) seenByThread.delete(threadId);
      set({ activeThread: threadId, events: [], toolBuffer: [] });
      if (!threadId) { set({ loading: false }); return; }
      try {
        await pull(threadId);
      } catch {
      } finally {
        if (get().activeThread === threadId) set({ loading: false });
      }
    },

    startPoll: (threadId) => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      set({ activeThread: threadId });
      timer = window.setInterval(() => void pull(threadId), POLL_MS);
    },

    /** 收尾：任务可能比轮询周期还快，停止前主动补拉一次最终快照 */
    stopPoll: async (threadId) => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      const tid = threadId ?? get().activeThread;
      if (!tid) return;
      if (get().activeThread && tid !== get().activeThread) return;
      try {
        await pull(tid);
      } catch {
      }
    },
  };
});

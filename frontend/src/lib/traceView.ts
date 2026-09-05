/* ================= 轨迹视图模型（纯函数） =================
   把后端的扁平事件流折叠成可渲染结构：
   run_start → 轮分隔；node_start + node_end → 合并成一行；run_end → 该轮收尾行。 */

import type { TraceEvent, TraceFin, TraceItem, TraceRow, TraceSep } from "../types";
import { estimateCost } from "../lib/pricing";

export interface TraceSummary {
  steps: number;
  totalMs: number;
  tokens: number;
  nTools: number;
  nLlm: number;
  nErr: number;
  avgMs: number;
  /** 本次会话估算成本（¥） */
  costCny: number;
  /** 单价是否精确已知（false = 回退档估算） */
  priceKnown: boolean;
  promptTokens: number;
  completionTokens: number;
  /** 缓存命中输入 token 数（累计） */
  cacheHitTokens: number;
  /** 缓存命中率 0..1（命中 / 输入总数），本对话（thread）全量累计 */
  cacheHitRate: number;
  /** 是否按高峰档计费 */
  peak: boolean;
}

export interface ChartBar {
  node: string;
  name: string;
  ms: number;
  err: boolean;
  /** 相对最长条的百分比宽度 */
  pct: number;
}

export interface TraceCharts {
  bars: ChartBar[];
  /** Token 累计序列 */
  points: number[];
  total: number;
}

export interface TraceView {
  items: TraceItem[];
  summary: TraceSummary | null;
  charts: TraceCharts | null;
}

/** 按时间排序并给每个事件打上轮次序号（run_start 递增） */
function sortWithRun(events: TraceEvent[]): (TraceEvent & { _run: number })[] {
  const sorted = [...events].sort(
    (a, b) => a.ts.localeCompare(b.ts) || (a.event === "run_start" ? -1 : 1),
  );
  let rc = 0;
  return sorted.map((e) => {
    if (e.event === "run_start") rc++;
    return { ...e, _run: rc };
  });
}

function isErr(e: { status?: string; tool?: { ok?: boolean } }): boolean {
  return e.status === "error" || e.tool?.ok === false;
}

/** 取一次节点调用的缓存命中输入 token 数（兼容各厂商字段命名） */
function cachedOf(u: {
  prompt_tokens_details?: { cached_tokens?: number };
  prompt_cache_hit_tokens?: number;
  cache_read_input_tokens?: number;
} | undefined): number {
  if (!u) return 0;
  return (
    u.prompt_tokens_details?.cached_tokens ||
    u.prompt_cache_hit_tokens ||
    u.cache_read_input_tokens ||
    0
  );
}

export function buildTraceView(events: TraceEvent[], model?: string): TraceView {
  const sorted = sortWithRun(events);
  const done = sorted.filter((e) => e.event === "node_end");

  /* ---------- 汇总卡（跨轮累计） ---------- */
  let summary: TraceSummary | null = null;
  if (done.length) {
    // 优先用事件透传的真实模型计费；参数 model（UI 选中）仅作 fallback
    const resolvedModel = model || done.find((e) => e.model)?.model;
    const steps = new Set(sorted.filter((e) => e.event === "node_start").map((e) => e.step)).size;
    const totalMs = done.reduce((a, e) => a + (e.duration_ms || 0), 0);
    let promptTokens = 0;
    let completionTokens = 0;
    let cacheHitTokens = 0;
    for (const e of done) {
      const u = e.usage;
      if (u) {
        promptTokens += u.prompt_tokens || 0;
        completionTokens += u.completion_tokens || 0;
        cacheHitTokens += cachedOf(u);
      }
    }
    // 用对话起始时刻判定峰/谷（而非面板渲染时刻），否则事后查看会误判档位、成本误差达 2 倍
    const est = estimateCost(promptTokens, completionTokens, resolvedModel, cacheHitTokens, new Date(sorted[0].ts));
    summary = {
      steps,
      totalMs,
      tokens: done.reduce((a, e) => a + (e.usage?.total_tokens || 0), 0),
      nTools: done.filter((e) => e.tool).length,
      nLlm: done.filter((e) => e.usage).length,
      nErr: done.filter(isErr).length,
      avgMs: totalMs / done.length,
      costCny: est.cost,
      priceKnown: est.known,
      promptTokens,
      completionTokens,
      cacheHitTokens,
      cacheHitRate: promptTokens > 0 ? cacheHitTokens / promptTokens : 0,
      peak: est.peak,
    };
  }

  /* ---------- 逐轮折叠：分隔行 → 节点行 → 收尾行 ---------- */
  interface RunBucket {
    sep?: TraceSep;
    nodes: TraceRow[];
    fin?: TraceFin;
    /** 该轮实际使用的模型（取 node_end 透传的 model，优先于 UI 选中模型） */
    model?: string;
  }
  const runs = new Map<number, RunBucket>();
  const bucket = (run: number): RunBucket => {
    let b = runs.get(run);
    if (!b) {
      b = { nodes: [] };
      runs.set(run, b);
    }
    return b;
  };
  /** node:step → 行引用，用于把 node_end 合并回 node_start 那一行 */
  const openRows = new Map<string, TraceRow>();

  for (const e of sorted) {
    const run = e._run;
    if (e.event === "run_start") {
      bucket(run).sep = { kind: "sep", key: `sep_${run}`, run, ts: e.ts };
      continue;
    }
    if (e.event === "run_end") {
      const b = bucket(run);
      let rp = 0;
      let rc = 0;
      let rcached = 0;
      for (const n of b.nodes) {
        const u = n.usage;
        if (u) {
          rp += u.prompt_tokens || 0;
          rc += u.completion_tokens || 0;
          rcached += cachedOf(u);
        }
      }
      // 用该轮起始时刻判定峰/谷（而非面板渲染时刻）；模型优先用该轮透传值
      const re = estimateCost(rp, rc, b.model || model, rcached, new Date(b.sep?.ts ?? e.ts));
      b.fin = {
        kind: "fin",
        key: `fin_${run}`,
        run,
        ok: e.status === "ok",
        total_steps: e.total_steps,
        duration_ms: e.duration_ms,
        tokens: e.tokens,
        costCny: re.cost,
        cached: rcached,
        cacheHitRate: rp > 0 ? rcached / rp : 0,
        peak: re.peak,
        error: e.error,
      };
      continue;
    }
    const nodeKey = `${e.node}:${e.step || 0}`;
    const rowKey = `${run}:${nodeKey}`;
    if (e.event === "node_start") {
      if (!openRows.has(rowKey)) {
        const row: TraceRow = {
          kind: "node",
          key: rowKey,
          run,
          ts: e.ts,
          node: e.node || "",
          step: e.step,
          running: true,
        };
        openRows.set(rowKey, row);
        bucket(run).nodes.push(row);
      }
    } else if (e.event === "node_end") {
      const open = openRows.get(rowKey);
      const patch = {
        ts: e.ts,
        running: false,
        status: e.status,
        dur: e.duration_ms,
        usage: e.usage,
        tool: e.tool,
        detail: e.detail,
        input: e.input,
        output: e.output,
        warns: e.warns,
      };
      if (open) Object.assign(open, patch);
      else
        bucket(run).nodes.push({
          kind: "node",
          key: rowKey,
          run,
          node: e.node || "",
          step: e.step,
          ...patch,
        });
      if (e.model) bucket(run).model = e.model;
    }
  }

  const items: TraceItem[] = [];
  for (const run of [...runs.keys()].sort((a, b) => a - b)) {
    const b = runs.get(run)!;
    if (b.sep) items.push(b.sep);
    items.push(...b.nodes);
    if (b.fin) items.push(b.fin);
  }

  /* ---------- 运行图表 ---------- */
  let charts: TraceCharts | null = null;
  if (done.length) {
    const bars = done.slice(-8);
    const maxMs = Math.max(...bars.map((b) => b.duration_ms || 0), 1);
    let acc = 0;
    const points: number[] = [];
    for (const e of done) {
      acc += e.usage?.total_tokens || 0;
      points.push(acc);
    }
    charts = {
      bars: bars.map((b) => ({
        node: b.node || "",
        name: b.tool?.name || b.node || "",
        ms: b.duration_ms || 0,
        err: isErr(b),
        pct: Math.max(2, Math.round(((b.duration_ms || 0) / maxMs) * 100)),
      })),
      points,
      total: acc,
    };
  }

  return { items, summary, charts };
}

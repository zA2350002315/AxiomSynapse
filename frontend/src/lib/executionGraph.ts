import type { TraceEvent } from "../types";
export function executionNodes(events: TraceEvent[], thread: string, after = 0) {
  const scoped = events.filter((event) => event.thread_id === thread && (!after || !Number.isFinite(Date.parse(event.ts)) || Date.parse(event.ts) >= after - 1000));
  const start = scoped.map((e) => e.event).lastIndexOf("run_start");
  const nodes = new Map<string, TraceEvent>();
  for (const event of scoped.slice(Math.max(0,start))) {
    if (!event.node || !["node_start","node_end"].includes(event.event)) continue;
    // GraphTracer emits start before step_count increments and end after it.
    const visit = event.step == null ? "" : event.step - (event.event === "node_end" ? 1 : 0);
    const key = event.node + ":" + visit;
    const previous = nodes.get(key);
    if (previous?.event === "node_end" && event.event === "node_start") continue;
    nodes.set(key,{ ...previous, ...event });
  }
  return [...nodes.entries()].map(([id,event]) => ({id,event}));
}
export function executionLabel(node: string) {
  const known: Record<string,string> = { llm:"模型推理", planner:"任务规划", plan:"任务规划", tools:"工具执行", tool:"工具执行", answer:"整理回答", finalize:"结果整理", analyze:"理解任务", branch:"任务路由", guard:"检查结果", finish:"完成", retrieve:"检索资料" };
  const name = node.replace(/_node$/, "");
  return ({verify:"检查结果", final:"整理交付", approval:"等待审批", fan:"并行分工"} as Record<string,string>)[name] || known[name] || node;
}

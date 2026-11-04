import type { Session, TraceEvent } from "../types";

export function taskNoticeAction(pending: boolean, recovery: boolean) {
  return pending ? "approval" : recovery ? "recover" : "chat";
}

export function programOutcome(program: { status: string; fallback?: boolean; acceptance?: { scope?: string } }) {
  if (program.status === "invalidated") return program.fallback
    ? { title: "原程序失效，已改用普通执行", description: "请检查本次执行结果。" }
    : { title: "原程序已失效", description: "请检查失效原因后重新执行任务。" };
  if (program.status === "failed") return { title: "本次执行未通过验收", description: "请检查验收结果后再继续。" };
  if (program.status === "verified" && program.acceptance?.scope === "query_structure") return { title: "查询结构检查通过", description: "已重新查询，结果内容仍需结合任务检查。" };
  if (program.status === "verified") return { title: "本次复用已通过验收", description: "已按保存的步骤执行，并核验实际产物。" };
  return { title: "程序状态待确认", description: "请查看执行记录。" };
}

/** Subscribe to task boundaries, not the text that changes with every streamed token. */
export function executionContext(state: { active: string | null; sessions: Record<string, Session>; busyThreads: Set<string> }) {
  const messages = state.active ? state.sessions[state.active]?.messages : undefined;
  const last = messages?.[messages.length - 1];
  let task = "当前会话任务";
  for (let index = (messages?.length || 0) - 1; index >= 0; index--) {
    const message = messages![index];
    if (message.role === "user") {
      if (typeof message.content === "string") task = message.content;
      break;
    }
  }
  return { active: state.active, busy: !!state.active && state.busyThreads.has(state.active),
    messageId: last?.id, pending: !!last?.pending, stopped: !!last?.stopped, duration: last?.duration_s, task };
}

/** Keep the current turn and current conversation separate from older trace history. */
export function currentExecution(events: TraceEvent[], threadId: string) {
  const scoped = events.filter((event) => event.thread_id === threadId);
  const start = scoped.map((event) => event.event).lastIndexOf("run_start");
  const turn = scoped.slice(Math.max(0, start));
  const nodes = new Map<string, TraceEvent>();
  for (const event of turn) {
    if (event.node && (event.event === "node_start" || event.event === "node_end")) {
      nodes.set(`${event.node}:${event.step ?? ""}`, event);
    }
  }
  const steps = [...nodes.values()];
  const ended = turn.some((event) => event.event === "run_end");
  return {
    steps,
    completed: steps.filter((event) => event.event === "node_end").length,
    current: ended ? undefined : [...steps].reverse().find((event) => event.event === "node_start")?.node,
    failed: turn.some((event) => event.status === "error" || event.error || event.tool?.ok === false),
  };
}

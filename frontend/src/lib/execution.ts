import type { Session, TraceEvent } from "../types";

export function taskNoticeAction(pending: boolean, recovery: boolean) {
  return pending ? "approval" : recovery ? "recover" : "chat";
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

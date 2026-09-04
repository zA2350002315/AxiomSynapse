/* ================= SSE 流式对话 =================
   /api/chat 与 /api/resume 在 Accept: text/event-stream 下按 `data: {...}\n\n`
   逐帧下发 token / pending / done / error；非 SSE 响应（旧端或降级）走 JSON 回退。 */

import type { A2aDelegation, ChatJsonResponse, PendingToolCall, SseEvent, TraceEvent } from "../types";

export interface TurnDone {
  kind: "done";
  reply?: string;
  step_count: number;
  degraded: boolean;
  memories_used: number;
  images: string[];
  stopped: boolean;
  thinking?: string[];
  thinking_logs?: string[];  // 后端 done 事件的实际字段名（server.py）
  skills_used?: string[];
  rules_count?: number;
  engine_warns?: string[];
  credit_note?: string;
  a2a_delegations?: A2aDelegation[];
}

export interface TurnPending {
  kind: "pending";
  tool_call: PendingToolCall;
}

export type TurnResult = TurnDone | TurnPending;

export interface TurnHandlers {
  /** 每收到一个 token 片段回调一次，full 为累计文本 */
  onToken?: (chunk: string, full: string) => void;
  /** 轨迹事件增量推送（节点起止实时到达，喂给 useTrace 立即可见） */
  onTrace?: (events: TraceEvent[]) => void;
}

/**
 * 跑一轮对话。成功时返回 done / pending 结果；服务端 error 帧或网络异常时抛错。
 * 流式路径下 token 通过 onToken 增量回调，避免整棵消息树重排。
 */
export async function runTurn(
  url: string,
  body: unknown,
  handlers: TurnHandlers = {},
  signal?: AbortSignal,
): Promise<TurnResult> {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });

  const ct = resp.headers.get("Content-Type") || "";

  /* ---------- 非 SSE 回退：一次性 JSON ---------- */
  if (!resp.ok || !ct.includes("text/event-stream") || !resp.body) {
    const data = (await resp.json()) as ChatJsonResponse;
    if (data.error && !data.pending)
      throw new Error(data.hint ? `${data.error}（${data.hint}）` : data.error);
    if (data.pending) return { kind: "pending", tool_call: data.tool_call || {} };
    const reply = data.reply || "";
    handlers.onToken?.(reply, reply);
    return {
      kind: "done",
      reply,
      step_count: data.step_count || 0,
      degraded: !!data.degraded,
      memories_used: data.memories_used || 0,
      images: data.images || [],
      stopped: false,
      thinking: data.thinking_logs || [],
      skills_used: data.skills_used || [],
      rules_count: data.rules_count || 0,
      engine_warns: data.engine_warns || [],
      credit_note: data.credit_note,
      a2a_delegations: data.a2a_delegations || [],
    };
  }

  /* ---------- SSE 逐帧解析 ---------- */
  const reader = resp.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  let full = "";
  let pendingEvt: PendingToolCall | null = null;
  let doneEvt: Extract<SseEvent, { type: "done" }> | null = null;
  let errText: string | null = null;

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      for (const line of frame.split("\n")) {
        if (!line.startsWith("data:")) continue;
        let ev: SseEvent;
        try {
          ev = JSON.parse(line.slice(5).trim()) as SseEvent;
        } catch {
          continue; // 半帧或心跳，忽略
        }
        if (ev.type === "token") {
          full += ev.content;
          handlers.onToken?.(ev.content, full);
        } else if (ev.type === "token_reset") {
          // 引擎声明新一轮 LLM 生成开始：清空累积（多轮 LLM 的增量不得叠加展示）
          full = "";
          handlers.onToken?.("", full);
        } else if (ev.type === "pending") {
          pendingEvt = ev.tool_call || {};
        } else if (ev.type === "done") {
          doneEvt = ev;
        } else if (ev.type === "error") {
          errText = ev.error;
        } else if (ev.type === "trace") {
          handlers.onTrace?.(ev.events || []);
        }
      }
    }
  }

  if (errText) throw new Error(errText);
  if (pendingEvt) return { kind: "pending", tool_call: pendingEvt };

  return {
    kind: "done",
    // done 事件的 reply 是服务端权威最终回复（state.final_output）；流式累积 full
    // 只是展示缓冲——多轮 LLM（工具轮/重写轮）的 token 曾被错误累加成复读串。
    reply: (doneEvt as { reply?: string })?.reply || full,
    step_count: doneEvt?.step_count || 0,
    degraded: !!doneEvt?.degraded,
    memories_used: doneEvt?.memories_used || 0,
    images: doneEvt?.images || [],
    stopped: !!doneEvt?.stopped,
    thinking: doneEvt?.thinking_logs || [],
    skills_used: doneEvt?.skills_used || [],
    rules_count: doneEvt?.rules_count || 0,
    engine_warns: doneEvt?.engine_warns || [],
    credit_note: doneEvt?.credit_note,
    a2a_delegations: doneEvt?.a2a_delegations || [],
  };
}

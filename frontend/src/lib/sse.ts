/* ================= SSE 流式对话 =================
   /api/chat 与 /api/resume 在 Accept: text/event-stream 下按 `data: {...}\n\n`
   逐帧下发 token / pending / done / error；非 SSE 响应（旧端或降级）走 JSON 回退。 */

import type { A2aDelegation, ChatJsonResponse, PendingToolCall, PlanStep, SseEvent, TraceEvent } from "../types";

/** 逐次工具调用明细（后端 tool_calls_log，用于工具成功率统计） */
export interface ToolCallDetail {
  name: string;
  ok: boolean;
  error: string | null;
  /** 调用参数的哈希摘要（后端 _args_key，用于去重/统计） */
  args_key?: string;
}

export interface TurnDone {
  kind: "done";
  reply?: string;
  step_count: number;
  degraded: boolean;
  memories_used: number;
  images: string[];
  stopped: boolean;
  approval_closed?: boolean;
  thinking?: string[];
  thinking_logs?: string[];  // 后端 done 事件的实际字段名（server.py）
  skills_used?: string[];
  engine_warns?: string[];
  plan?: PlanStep[];
  a2a_delegations?: A2aDelegation[];
  /** 本轮命中的工具名称列表（去重） */
  tools_used?: string[];
  /** 逐次工具调用明细（成功/失败/错误，用于工具成功率统计） */
  tool_calls?: ToolCallDetail[];
  total_tokens?: number;
  input_tokens?: number;
  cache_read_tokens?: number;
  cache_hit_rate?: number;
  duration_s?: number;
}

export interface TurnPending {
  kind: "pending";
  tool_call: PendingToolCall;
  approval_id?: string;
}

export type TurnResult = TurnDone | TurnPending;

export interface TurnHandlers {
  /** 每收到一个 token 片段回调一次，full 为累计文本 */
  onToken?: (chunk: string, full: string) => void;
  /** 实时思考段增量：segments 为完整段落数组（每段=一轮 LLM 的 reasoning，
      与 done 事件的 thinking_logs 同构；调用方直接 patch 到消息 thinking 即可） */
  onThinking?: (segments: string[]) => void;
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
    const raw = (await resp.json()) as Record<string, unknown> | null;
    // 统一成功信封 {"ok":true,"data":{...}}：/api/resume 等返回的字段嵌套在 data 下，
    // 必须解包；fail() 为扁平 {ok:false,error}，保持原样。否则 reply 恒读成空，
    // 最终误显示"模型未返回内容"（审批回执路径实测）。
    const data = (raw?.data && typeof raw.data === "object" ? raw.data : raw) as ChatJsonResponse | null;
    if (!resp.ok || !data) throw new Error(data?.error || `HTTP ${resp.status}`);
    const approvalFinished = url === "/api/resume" && typeof data.reply === "string";
    if (data.error && !data.pending && !approvalFinished)
      throw new Error(data.hint ? `${data.error}（${data.hint}）` : data.error);
    if (data.pending) return { kind: "pending", tool_call: data.tool_call || {}, approval_id: data.approval_id };
    const reply = approvalFinished && data.error
      ? [data.reply, data.error].filter(Boolean).join("\n\n")
      : data.reply || "";
    handlers.onToken?.(reply, reply);
    return {
      kind: "done",
      reply,
      step_count: data.step_count || 0,
      degraded: !!data.degraded,
      memories_used: data.memories_used || 0,
      images: data.images || [],
      stopped: false,
      approval_closed: data.approval_closed,
      thinking: data.thinking_logs || [],
      skills_used: data.skills_used || [],
      engine_warns: data.engine_warns || [],
      plan: data.plan || [],
      a2a_delegations: data.a2a_delegations || [],
      total_tokens: data.total_tokens,
      input_tokens: data.input_tokens,
      cache_read_tokens: data.cache_read_tokens,
      cache_hit_rate: data.cache_hit_rate,
      duration_s: data.duration_s,
    };
  }

  /* ---------- SSE 逐帧解析 ---------- */
  const reader = resp.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  let full = "";
  let pendingEvt: TurnPending | null = null;
  let doneEvt: Extract<SseEvent, { type: "done" }> | null = null;
  let errText: string | null = null;

  // 心跳保活：SSE 流若超过 90s 无任何帧到达，判定连接静默断开，主动抛错而非无限挂起。
  // 后端若发心跳帧（半帧或 :keepalive 注释行）会重置计时；正常 token 帧更会重置。
  const HEARTBEAT_MS = 90_000;
  let heartbeatTimer: ReturnType<typeof setTimeout> | null = null;
  // 超时自 cancel 的区分标记：reader.cancel() 在部分浏览器上让 reader.read()
  // 以 AbortError 拒绝，会与用户主动 abort(signal) 撞同一异常类型。靠此标记
  // 优先判定为超时，抛错给上层显示"连接超时"，而不是误报"已停止生成"。
  let timedOut = false;
  const kickHeartbeat = () => {
    if (heartbeatTimer) clearTimeout(heartbeatTimer);
    timedOut = false; // 有数据到达即解除（防御性：超时后流必已终结，正常路径不会复用）
    heartbeatTimer = setTimeout(() => {
      timedOut = true;
      errText = `流式连接超时（${HEARTBEAT_MS / 1000}s 无数据），网络可能已断开`;
      try { reader.cancel(); } catch { /* ignore */ }
    }, HEARTBEAT_MS);
  };
  kickHeartbeat();

  // 实时思考段累积（2026-09-06）：reasoning delta 独立于 content 上抛。
  // 惰性封段——reasoning_reset（新一轮 LLM 生成前）若当前段为空则不产生空段；
  // 有内容的段才 push，保证与后端 thinking_logs（每轮一段）结构一致。
  let rSegs: string[] = [];
  let rCur = "";
  const emitThinking = () => {
    handlers.onThinking?.(rCur ? [...rSegs, rCur] : rSegs);
  };

  try {
  readLoop:
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    kickHeartbeat();
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      // SSE 规范：同帧内多行 data: 用换行符拼接后再 JSON.parse
      const dataLines: string[] = [];
      for (const line of frame.split("\n")) {
        if (line.startsWith(":")) continue; // SSE 注释/心跳行（:keepalive）
        if (!line.startsWith("data:")) continue;
        dataLines.push(line.slice(5).trim());
      }
      if (dataLines.length === 0) continue;
      const payload = dataLines.join("\n");
      // OpenAI 风格结束标记
      if (payload === "[DONE]") break readLoop;
      let ev: SseEvent;
      try {
        ev = JSON.parse(payload) as SseEvent;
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
      } else if (ev.type === "reasoning") {
        rCur += ev.content;
        emitThinking();
      } else if (ev.type === "reasoning_reset") {
        // 新一轮 LLM 的思考段边界：封存旧段（惰性：空段不产生）
        if (rCur) {
          rSegs.push(rCur);
          rCur = "";
        }
        emitThinking();
      } else if (ev.type === "pending") {
        pendingEvt = { kind: "pending", tool_call: ev.tool_call || {}, approval_id: ev.approval_id };
      } else if (ev.type === "done") {
        doneEvt = ev;
      } else if (ev.type === "error") {
        errText = ev.error;
      } else if (ev.type === "trace") {
        handlers.onTrace?.(ev.events || []);
      }
    }
  }
  } catch (e) {
    if (heartbeatTimer) clearTimeout(heartbeatTimer);
    // 心跳超时主动 cancel：即便底层以 AbortError 拒绝也按超时抛错，
    // 不能落到下方"用户停止"分支返回 stopped:true（2026-09-11）。
    if (timedOut) {
      throw new Error(errText || `流式连接超时（${HEARTBEAT_MS / 1000}s 无数据），网络可能已断开`);
    }
    // 用户主动停止：AbortError 不算错误，返回 stopped 结果
    if (e instanceof DOMException && e.name === "AbortError") {
      return { kind: "done", reply: full, step_count: 0, degraded: false, memories_used: 0, images: [], stopped: true, thinking: rSegs, skills_used: [], engine_warns: [], plan: [], a2a_delegations: [], total_tokens: undefined };
    }
    throw e;
  }

  if (heartbeatTimer) clearTimeout(heartbeatTimer);
  if (errText) throw new Error(errText);
  if (pendingEvt) return pendingEvt;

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
    engine_warns: doneEvt?.engine_warns || [],
    plan: doneEvt?.plan || [],
    a2a_delegations: doneEvt?.a2a_delegations || [],
    total_tokens: doneEvt?.total_tokens,
    input_tokens: doneEvt?.input_tokens,
    cache_read_tokens: doneEvt?.cache_read_tokens,
    cache_hit_rate: doneEvt?.cache_hit_rate,
    duration_s: doneEvt?.duration_s,
  };
}

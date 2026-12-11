import { toWireMessages } from "../../lib/api";
import { compactTurnTrace } from "../../lib/executionGraph";
import { notify } from "../../lib/notify";
import { runTurn } from "../../lib/sse";
import type { ChatMessage, Session, TraceEvent } from "../../types";
import { useTrace } from "../trace";
import { toast } from "../ui";
import { useUsage } from "../usage";
import { syncAndBroadcast } from "./sync";

export interface ResumeOption {
  decision: string;
  note?: string;
  approvalId?: string;
  messageId: string;
}

export interface TurnHelpers {
  requireModel: () => boolean;
  getModel: () => string;
  getSession: (id: string) => Session | undefined;
  updateSession: (id: string, fn: (s: Session) => Session) => void;
  pushMsg: (id: string, msg: Omit<ChatMessage, "id">) => string;
  patchLast: (id: string, patch: Partial<ChatMessage>) => void;
  replaceLast: (id: string, msg: Omit<ChatMessage, "id">) => void;
  markBusy: (threadId: string, controller: AbortController) => void;
  clearBusy: (threadId: string) => void;
}

/** 跑一轮：resumeOpt 为空走 /api/chat，否则走 /api/resume（审批回执，非流式） */
export async function executeConsoleTurn(
  helpers: TurnHelpers,
  threadId: string,
  resumeOpt: ResumeOption | null,
  opts?: { regenerateFrom?: string },
  mode: "ask" | "code" = "code",
) {
  if (!helpers.requireModel()) return;
  const trace = useTrace.getState();
  // P2-2：本轮事件就地缓冲——切会话后 trace.events 会被清空重灌，
  // 不能再用「全局 events.length」当切片起点，否则本轮用量静默丢失。
  const turnEvents: TraceEvent[] = [];
  const turnTrace: TraceEvent[] = [];
  const turnStart = Date.now();
  const controller = new AbortController();
  helpers.markBusy(threadId, controller);
  trace.markSendStart();
  trace.startPoll(threadId);

  const wire = toWireMessages(helpers.getSession(threadId)?.messages ?? []);
  const body: Record<string, unknown> = {
    messages: wire,
    thread_id: threadId,
  };
  // 未选模型时不发字段：后端按 models.json 的 default_model 解析（配置唯一真源，
  // 两者皆无则后端返回 400 + hint，前端原样呈现指引）
  const model = helpers.getModel();
  if (model) body.model = model;
  if (resumeOpt) {
    body.decision = resumeOpt.decision;
    body.note = resumeOpt.note;
    body.approval_id = resumeOpt.approvalId;
  }
  if (opts?.regenerateFrom) body.regenerate_from = opts.regenerateFrom;
  body.mode = mode;
  const url = resumeOpt ? "/api/resume" : "/api/chat";

  // 流式占位气泡：token 到达后原地增长，不重排整个列表
  const placeholderId = helpers.pushMsg(threadId, {
    role: "assistant",
    content: "",
    streaming: true,
    tools: [],
    step_count: 0,
  });

  let rafId: number | null = null;
  let flushText = "";
  const cancelFlush = () => {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  };
  // 实时思考（2026-09-06）：reasoning delta 独立通道 rAF 节流 patch msg.thinking，
  // 与 content 通道同构——思考字逐帧长进折叠块，不必等整轮结束
  let rafThinking: number | null = null;
  let flushThinking: string[] | null = null;
  const cancelThinking = () => {
    if (rafThinking !== null) {
      cancelAnimationFrame(rafThinking);
      rafThinking = null;
    }
  };

  let persistTurn = true;
  try {
    const result = await runTurn(
      url,
      body,
      {
        onToken: (_chunk, full) => {
          // 每渲染帧至多 patch 一次，且始终携带最新 full：不跳字、不触发整列表重排
          flushText = full;
          if (rafId !== null) return;
          rafId = requestAnimationFrame(() => {
            rafId = null;
            helpers.patchLast(threadId, { content: flushText });
          });
        },
        // 思考实时：段数组直落 msg.thinking（ThinkingBlock 折叠块内展开跳动）
        onThinking: (segs) => {
          flushThinking = segs;
          if (rafThinking !== null) return;
          rafThinking = requestAnimationFrame(() => {
            rafThinking = null;
            helpers.patchLast(threadId, { thinking: flushThinking ?? [] });
          });
        },
        // 轨迹真·实时：SSE 推送的事件直接进 trace store（轮询降为兜底）；
        // 同时并入本轮本地缓冲（与 activeThread 解耦，切会话后用量仍可聚合）
        onTrace: (evs) => {
          turnEvents.push(...evs);
          useTrace.getState().ingestTrace(evs);
          turnTrace.push(...compactTurnTrace(evs, threadId));
          helpers.patchLast(threadId, { execution_trace: [...turnTrace] });
        },
      },
      controller.signal,
    );
    cancelFlush();
    cancelThinking();

    if (resumeOpt) {
      helpers.updateSession(threadId, (s) => ({
        ...s,
        messages: s.messages.filter((m) => m.id !== resumeOpt.messageId),
      }));
    }
    if (result.kind === "pending") {
      helpers.replaceLast(threadId, {
        role: "assistant",
        content: "",
        pending: true,
        tool_call: result.tool_call,
        approval_id: result.approval_id,
      });
    } else {
      persistTurn = !result.approval_closed;
      const localTools = turnEvents
        .filter((ev) => ev.event === "node_end" && ev.tool)
        .map((ev) => ({
          name: ev.tool!.name,
          args: ev.tool!.args,
          ok: !!ev.tool!.ok,
          dur: Math.round(ev.duration_ms || 0),
        }));
      const tools = localTools.length
        ? localTools
        : useTrace.getState().toolBuffer.map((ev) => ({
            name: ev.tool.name,
            args: ev.tool.args,
            ok: !!ev.tool.ok,
            dur: ev.dur,
          }));
      const partial = typeof flushText === "string" ? flushText.trimEnd() : "";
      const finalContent = result.stopped
        ? (partial ? `${partial}\n\n⏹ 已停止生成` : "⏹ 已停止生成")
        : result.reply || flushText;
      // 防御：模型未产出任何文本时，给用户明确提示而非空气泡
      const displayContent =
        finalContent ||
        (result.step_count > 0
          ? `（本轮执行了 ${result.step_count} 步，但模型未产出最终文本。可追问「总结结果」或重发。）`
          : "（模型未返回内容，请重试。）");
      helpers.replaceLast(threadId, {
        role: "assistant",
        content: displayContent,
        streaming: false,
        tools,
        step_count: result.step_count,
        degraded: result.degraded,
        memories_used: result.memories_used,
        images: result.images,
        stopped: result.stopped,
        thinking: result.thinking_logs ?? result.thinking,
        skills_used: result.skills_used,
        engine_warns: result.engine_warns,
        plan: result.plan,
        a2a_delegations: result.a2a_delegations,
        total_tokens: result.total_tokens,
        input_tokens: result.input_tokens,
        cache_read_tokens: result.cache_read_tokens,
        cache_hit_rate: result.cache_hit_rate,
        duration_s: result.duration_s,
      });
      // 记录本轮用量（从本轮本地 trace events 聚合，与是否切会话无关）
      try {
        let promptTok = 0,
          compTok = 0,
          cacheTok = 0,
          totalTok = 0,
          toolCnt = 0;
        let modelName = helpers.getModel() || "default";
        for (const ev of turnEvents) {
          if (ev.usage) {
            promptTok += ev.usage.prompt_tokens || 0;
            compTok += ev.usage.completion_tokens || 0;
            cacheTok += ev.usage.prompt_cache_hit_tokens || ev.usage.prompt_tokens_details?.cached_tokens || 0;
            totalTok += ev.usage.total_tokens || 0;
          }
          if (ev.model) modelName = ev.model;
          if (ev.tool) toolCnt++;
        }
        if (totalTok > 0) {
          useUsage.getState().record({
            model: modelName,
            promptTokens: promptTok,
            completionTokens: compTok,
            cacheHitTokens: cacheTok,
            totalTokens: totalTok,
            durationMs: Date.now() - turnStart,
            toolCalls: toolCnt,
          });
        }
      } catch {
        /* 用量记录失败不影响主流程 */
      }
      if (!result.stopped) notify("done", result.reply);
    }
  } catch (err) {
    cancelFlush();
    cancelThinking();
    if (resumeOpt) {
      persistTurn = false;
      helpers.updateSession(threadId, (s) => ({
        ...s,
        messages: s.messages.filter((m) => m.id !== placeholderId),
      }));
      toast("未收到审批回执，可以在审批卡上重试");
    } else if (err instanceof DOMException && err.name === "AbortError") {
      // 用户主动点击停止：保留已生成的流式内容，不清空已有输出
      const partial = typeof flushText === "string" ? flushText.trimEnd() : "";
      helpers.replaceLast(threadId, {
        role: "assistant",
        streaming: false,
        content: partial ? `${partial}\n\n⏹ 已停止生成` : "⏹ 已停止生成",
        stopped: true,
      });
    } else {
      const raw = err instanceof Error ? err.message : String(err);
      const friendly =
        raw.includes("Failed to fetch") || raw.includes("NetworkError")
          ? "网络连接中断"
          : raw.includes("timeout") || raw.includes("超时")
          ? "响应超时，服务可能繁忙"
          : raw;
      // 断线 UX：保留已生成的部分，明确告知连接中断
      const partial = typeof flushText === "string" ? flushText : "";
      helpers.replaceLast(threadId, {
        role: "assistant",
        streaming: false,
        content:
          (partial ? partial + "\n\n" : "") +
          "⚠️ " +
          friendly +
          "。已生成的部分已保留，可检查服务后重新发送。",
      });
      notify("error", friendly);
    }
  }

  if (persistTurn) {
    if (turnTrace.length) helpers.patchLast(threadId, { execution_trace: turnTrace });
    syncAndBroadcast(threadId, "updated");
  }
  await useTrace.getState().stopPoll(threadId);
  helpers.clearBusy(threadId);
}

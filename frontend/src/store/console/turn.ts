import { toWireMessages } from "../../lib/api";
import { compactTurnTrace } from "../../lib/executionGraph";
import { notify } from "../../lib/notify";
import { runTurn } from "../../lib/sse";
import type { ChatMessage, Session, TraceEvent } from "../../types";
import { useTrace } from "../trace";
import { toast, useUi } from "../ui";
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
          flushText = full;
          if (rafId !== null) return;
          rafId = requestAnimationFrame(() => {
            rafId = null;
            helpers.patchLast(threadId, { content: flushText });
          });
        },
        onThinking: (segs) => {
          flushThinking = segs;
          if (rafThinking !== null) return;
          rafThinking = requestAnimationFrame(() => {
            rafThinking = null;
            helpers.patchLast(threadId, { thinking: flushThinking ?? [] });
          });
        },
        onTrace: (evs) => {
          turnEvents.push(...evs);
          useTrace.getState().ingestTrace(evs);
          turnTrace.push(...compactTurnTrace(evs, threadId));
          helpers.patchLast(threadId, { execution_trace: [...turnTrace] });
          // 自动联动右侧工作台：AI 写入/编辑文件时实时在右侧打开或刷新预览
          for (const ev of evs) {
            if (ev.event === "node_end" && ev.tool?.ok) {
              const tname = (ev.tool.name || "").toLowerCase();
              if (tname === "write_file" || tname === "edit_file" || tname === "save_file") {
                const args = ev.tool.args as Record<string, unknown> | undefined;
                const p = typeof args?.path === "string" ? args.path : typeof args?.output_path === "string" ? args.output_path : "";
                const content = typeof args?.content === "string" ? args.content : "";
                if (p) {
                  const uiState = useUi.getState();
                  if (/\.(?:html?|htm)$/i.test(p) && /<(?:!doctype\s+html|html|body|canvas|div)\b/i.test(content)) {
                    const titleMatch = /<title[^>]*>(.*?)<\/title>/i.exec(content);
                    uiState.openOrFocusDockTab("app-preview", content.trim(), titleMatch?.[1]?.trim() || p.split(/[\\/]/).pop() || "Preview");
                  } else {
                    uiState.openOrFocusDockTab("file", p);
                  }
                  const rev = uiState.dockTabs.find((t) => t.kind === "review");
                  if (rev) uiState.updateDockTab(rev.id, { reloadSeq: (rev.reloadSeq || 0) + 1 });
                }
              }
            }
          }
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
        total_tokens: result.total_tokens,
        input_tokens: result.input_tokens,
        cache_read_tokens: result.cache_read_tokens,
        cache_hit_rate: result.cache_hit_rate,
        duration_s: result.duration_s,
        program: result.program,
        auto_program: result.auto_program,
      });
      // 若本轮生成了 ```app 交互页面，自动在右侧工作台同步渲染预览
      const appMatch = /```app[^\r\n]*\r?\n([\s\S]*?)```/i.exec(displayContent);
      if (appMatch?.[1]?.trim()) {
        const titleMatch = /<title[^>]*>(.*?)<\/title>/i.exec(appMatch[1]);
        useUi.getState().openOrFocusDockTab("app-preview", appMatch[1].trim(), titleMatch?.[1]?.trim() || "应用预览");
      } else if (result.auto_program) {
        const uiState = useUi.getState();
        if (uiState.dockOpen && uiState.dockTabs.some((t) => t.kind === "programs")) {
          uiState.openOrFocusDockTab("programs");
        }
      }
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

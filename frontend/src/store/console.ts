/* ================= 控制台主状态（会话 / 消息 / 发送流程） =================
   localStorage 键沿用旧版 synapse_console_v2 且保持完全相同的 JSON 形状，
   老用户刷新后历史会话可直接继承。 */

import { create } from "zustand";
import { persist, type PersistStorage } from "zustand/middleware";
import {
  clearThreadOnServer,
  fetchModelsConfig,
  stopGeneration,
  toWireMessages,
  uploadFile,
} from "../lib/api";
import { runTurn } from "../lib/sse";
import type { ChatMessage, ContentPart, ModelsConfig, PendingUpload, PersistedState, Session, UploadedFile } from "../types";
import { notify, requestNotifyPermission } from "../lib/notify";
import { ws } from "../lib/ws";
import { toast } from "./ui";
import { useTrace } from "./trace";
import { useUsage } from "../store/usage";

const STORE_KEY = "synapse_console_v2";
/** 前端不再硬编码默认模型：空 = 请求不带 model 字段，由后端按 models.json 的
 *  default_model 解析（后端唯一真源）。启动时 syncDefaultModel 会再把配置值写进来。 */
const DEFAULT_MODEL = "";

/** 把模型 id 解析为可读显示名（label → model → id），全 UI 统一口径，避免各组件显示不一致 */
function resolveModelLabel(cfg: ModelsConfig | null, id: string): string {
  if (!id) return "默认模型";
  const m = cfg?.models?.find((x) => x.id === id);
  return m?.label || m?.model || id;
}

/* 上传中占位：key 自增 + AbortController 映射（模块级，不进 store，避免 persist 序列化） */
let _uploadKey = 0;
const _uploadCtrls = new Map<number, AbortController>();

/** 消息稳定 id：时间戳 + 随机数，用于 React key（避免 index 复用导致 DOM 错位） */
let _msgIdSeq = 0;
function _genMsgId(): string {
  _msgIdSeq += 1;
  return "m" + Date.now().toString(36) + _msgIdSeq.toString(36);
}

interface ConsoleState extends PersistedState {
  busy: boolean;
  /** 当前正在生成的会话 id（切走后顶栏显示指示器可跳回） */
  busyThread: string | null;
  attachments: UploadedFile[];
  /** 上传中占位（选中即显示，上传完成转 attachments，可取消） */
  pendingUploads: PendingUpload[];
  abortController: AbortController | null;

  /* 会话 */
  newSession: () => void;
  switchSession: (id: string) => void;
  delSession: (id: string) => void;
  renameSession: (id: string, title: string) => void;
  togglePin: (id: string) => void;
  setSessionTag: (id: string, tag: string | null) => void;
  batchDel: (ids: string[]) => void;
  clearThread: () => void;
  deleteMessage: (index: number) => void;
  editAndResend: (index: number, newText: string) => void;
  setModel: (m: string, label?: string) => void;
  /** 当前模型的可读显示名（label || model || id），Sidebar / 输入区统一取这里 */
  modelLabel: string;
  /** 把聊天实际发出的 model 同步为配置里的 default_model */
  syncDefaultModel: () => Promise<void>;
  /** 从服务端拉取历史（服务端为权威源；首次把 localStorage 上传做迁移） */
  hydrate: () => Promise<void>;
  /** 回写单个会话到服务端 */
  syncThread: (id: string) => void;

  /* 附件 */
  addFiles: (files: FileList | File[]) => Promise<void>;
  removeAttachment: (i: number) => void;
  /** 取消上传中文件（abort 请求 + 移除占位） */
  cancelUpload: (key: number) => void;

  /* 发送 / 审批 / 停止 */
  send: (text: string) => Promise<void>;
  resume: (decision: "approve" | "reject", note?: string) => Promise<void>;
  stop: () => Promise<void>;
  /** 消息反馈：点赞/点踩（同值再点取消），立即 syncThread 持久化 */
  setFeedback: (index: number, fb: "up" | "down") => void;
  /** 重新生成：截掉末尾 assistant 回复，基于原上下文重跑一轮 */
  regenerate: () => Promise<void>;
}

/** persist 写盘防抖：流式输出时每秒数十次状态变更，每次都 JSON.stringify
 *  整个 sessions（可能几百 KB）写 localStorage 会阻塞主线程。300ms 防抖
 *  合并高频写入，只落最新一次；页面卸载前 flush 确保不丢数据。 */
let _lsWriteTimer: number | null = null;
let _lsPendingWrite: { name: string; value: PersistedState } | null = null;
function _flushLsWrite() {
  if (_lsWriteTimer !== null) {
    clearTimeout(_lsWriteTimer);
    _lsWriteTimer = null;
  }
  if (!_lsPendingWrite) return;
  try {
    localStorage.setItem(_lsPendingWrite.name, JSON.stringify(_lsPendingWrite.value));
  } catch {
    /* 隐私模式 / 配额满：忽略，内存态仍可用 */
  }
  _lsPendingWrite = null;
}
if (typeof window !== "undefined") {
  window.addEventListener("beforeunload", _flushLsWrite);
}

/** 自定义存储：只写 {sessions, active, settings} 裸对象，与旧版格式二进制兼容 */
const legacyStorage: PersistStorage<PersistedState> = {
  getItem: (name) => {
    try {
      const raw = localStorage.getItem(name);
      if (!raw) return null;
      return { state: JSON.parse(raw) as PersistedState };
    } catch {
      return null;
    }
  },
  setItem: (name, value) => {
    // 防抖合并：流式输出时每秒数十次写入，只保留最新一次，300ms 后落盘
    _lsPendingWrite = { name, value: value.state as PersistedState };
    if (_lsWriteTimer !== null) return;
    _lsWriteTimer = window.setTimeout(() => {
      _lsWriteTimer = null;
      _flushLsWrite();
    }, 300);
  },
  removeItem: (name) => {
    // 移除前先 flush 待写数据，避免 remove 被后续防抖写覆盖
    _flushLsWrite();
    localStorage.removeItem(name);
  },
};

export const useConsole = create<ConsoleState>()(
  persist(
    (set, get) => {
      /* ---------- 内部工具 ---------- */

      const updateSession = (id: string, fn: (s: Session) => Session) =>
        set((st) => {
          const sess = st.sessions[id];
          if (!sess) return st;
          return { sessions: { ...st.sessions, [id]: fn(sess) } };
        });

      const pushMsg = (id: string, msg: ChatMessage) =>
        updateSession(id, (s) => ({ ...s, messages: [...s.messages, { ...msg, id: _genMsgId(), ts: msg.ts ?? Date.now() }] }));

      const patchLast = (id: string, patch: Partial<ChatMessage>) =>
        updateSession(id, (s) => {
          if (!s.messages.length) return s;
          const msgs = s.messages.slice();
          msgs[msgs.length - 1] = { ...msgs[msgs.length - 1], ...patch };
          return { ...s, messages: msgs };
        });

      const replaceLast = (id: string, msg: ChatMessage) =>
        updateSession(id, (s) => {
          const msgs = s.messages.slice();
          if (msgs.length) {
            const oldId = msgs[msgs.length - 1].id;
            msgs[msgs.length - 1] = oldId ? { ...msg, id: oldId } : msg;
          } else {
            msgs.push(msg);
          }
          return { ...s, messages: msgs };
        });

      /** 跑一轮：resumeOpt 为空走 /api/chat，否则走 /api/resume（审批回执，非流式） */
      const doTurn = async (
        threadId: string,
        resumeOpt: { decision: string; note?: string } | null,
    opts?: { regenerateFrom?: string },
      ) => {
        const trace = useTrace.getState();
        const traceStartIdx = trace.events.length;
        const turnStart = Date.now();
        const controller = new AbortController();
        set({ busy: true, abortController: controller, busyThread: threadId });
        trace.markSendStart();
        trace.startPoll(threadId);

        const wire = toWireMessages(get().sessions[threadId]?.messages ?? []);
        const body: Record<string, unknown> = {
          messages: wire,
          thread_id: threadId,
        };
        // 未选模型时不发字段：后端按 models.json 的 default_model 解析（配置唯一真源，
        // 两者皆无则后端返回 400 + hint，前端原样呈现指引）
        if (get().settings.model) body.model = get().settings.model;
        if (resumeOpt) Object.assign(body, resumeOpt);
        if (opts?.regenerateFrom) body.regenerate_from = opts.regenerateFrom;
        const url = resumeOpt ? "/api/resume" : "/api/chat";

        // 流式占位气泡：token 到达后原地增长，不重排整个列表
        pushMsg(threadId, { role: "assistant", content: "", streaming: true, tools: [], step_count: 0 });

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

        try {
          const result = await runTurn(url, body, {
            onToken: (_chunk, full) => {
              // 每渲染帧至多 patch 一次，且始终携带最新 full：不跳字、不触发整列表重排
              flushText = full;
              if (rafId !== null) return;
              rafId = requestAnimationFrame(() => {
                rafId = null;
                patchLast(threadId, { content: flushText });
              });
            },
            // 思考实时：段数组直落 msg.thinking（ThinkingBlock 折叠块内展开跳动）
            onThinking: (segs) => {
              flushThinking = segs;
              if (rafThinking !== null) return;
              rafThinking = requestAnimationFrame(() => {
                rafThinking = null;
                patchLast(threadId, { thinking: flushThinking ?? [] });
              });
            },
            // 轨迹真·实时：SSE 推送的事件直接进 trace store（轮询降为兜底）
            onTrace: (evs) => useTrace.getState().ingestTrace(evs),
          }, controller.signal);
          cancelFlush();
          cancelThinking();

          if (result.kind === "pending") {
            replaceLast(threadId, {
              role: "assistant",
              pending: true,
              tool_call: result.tool_call,
            });
          } else {
            const tools = useTrace.getState().toolBuffer.map((ev) => ({
              name: ev.tool.name,
              args: ev.tool.args,
              ok: !!ev.tool.ok,
              dur: ev.dur,
            }));
            replaceLast(threadId, {
              role: "assistant",
              content: result.stopped ? "⏹ 已停止生成" : (result.reply || flushText),
              streaming: false,
              tools,
              step_count: result.step_count,
              degraded: result.degraded,
              memories_used: result.memories_used,
              images: result.images,
              stopped: result.stopped,
              thinking: result.thinking_logs ?? result.thinking,
              // 长任务陪伴感：页面在后台时完成 → 标题闪烁 + 桌面通知

              skills_used: result.skills_used,
              engine_warns: result.engine_warns,
              plan: result.plan,
              a2a_delegations: result.a2a_delegations,
            });
            // 记录本轮用量（从 trace events 聚合）
            try {
              const allEvents = useTrace.getState().events;
              const turnEvents = allEvents.slice(traceStartIdx);
              let promptTok = 0, compTok = 0, cacheTok = 0, totalTok = 0, toolCnt = 0;
              let modelName = get().settings.model || "default";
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
            } catch { /* 用量记录失败不影响主流程 */ }
            if (!result.stopped) notify("done", result.reply);
          }
        } catch (err) {
          cancelFlush();
          cancelThinking();
          if (err instanceof DOMException && err.name === "AbortError") {
            // 用户主动点击停止
            replaceLast(threadId, { role: "assistant", content: "⏹ 已停止生成", stopped: true });
          } else {
            const msg = err instanceof Error ? err.message : String(err);
            // 断线 UX（P1）：保留已生成的部分，明确告知连接中断，而不是整条替换成错误
            const partial = typeof flushText === "string" ? flushText : "";
            replaceLast(threadId, {
              role: "assistant",
              streaming: false,
              content: (partial ? partial + "\n\n" : "") +
                "⚠️ 连接中断（" + msg + "）。已生成的部分已保留，可检查服务后在原会话重发。",
            });
            notify("error", msg);
          }
        }

        updateSession(threadId, (s) => ({ ...s, ts: Date.now() }));
        get().syncThread(threadId);
        await useTrace.getState().stopPoll(threadId);
        set({ busy: false, abortController: null, busyThread: null });
      };

      /* ---------- 对外 actions ---------- */

      return {
        sessions: {},
        active: null,
        settings: { model: DEFAULT_MODEL, groups: [] },
        modelLabel: "",
        busy: false,
        busyThread: null,
        attachments: [],
        pendingUploads: [],
        abortController: null,

        newSession: () => {
          const id = "t" + Date.now().toString(36);
          set((st) => ({
            sessions: { ...st.sessions, [id]: { title: "新会话", messages: [], ts: Date.now() } },
            active: id,
          }));
          void useTrace.getState().loadForThread(id);
          toast("已新建会话 ✨");
          ws.broadcast("sessions", { action: "create", id });
        },

        switchSession: (id) => {
          // 不拦截 busy：doTurn 内所有消息写入都按 threadId 显式落库，
          // 与 active 无关，切走后后台那轮仍安全写完自己的线程。
          // 否则生成中(或卡死)点旧会话会被永久拦下，只剩"处理中"提示、无法查看。
          set({ active: id });
          void useTrace.getState().loadForThread(id);
        },

        delSession: (id) => {
          set((st) => {
            const sessions = { ...st.sessions };
            delete sessions[id];
            let active = st.active;
            if (active === id) {
              const rest = Object.entries(sessions).sort((a, b) => b[1].ts - a[1].ts);
              active = rest.length ? rest[0][0] : null;
            }
            return { sessions, active };
          });
          fetch(`/api/sessions/${id}`, { method: "DELETE" }).catch(() => {});
          ws.broadcast("sessions", { action: "delete", id });
        },

        renameSession: (id, title) => {
          const t = title.trim();
          if (!t) return;
          updateSession(id, (s) => ({ ...s, title: t.slice(0, 40) }));
          get().syncThread(id);
          ws.broadcast("sessions", { action: "rename", id, title: t.slice(0, 40) });
        },

        togglePin: (id) => {
          updateSession(id, (s) => ({ ...s, pinned: !s.pinned }));
        },

        setSessionTag: (id, tag) => {
          updateSession(id, (s) => ({ ...s, tag: tag ?? undefined }));
        },

        batchDel: (ids) => {
          if (!ids.length) return;
          const drop = new Set(ids);
          set((st) => {
            const sessions = { ...st.sessions };
            for (const id of drop) delete sessions[id];
            let active = st.active;
            if (active && drop.has(active)) {
              const rest = Object.entries(sessions).sort((a, b) => b[1].ts - a[1].ts);
              active = rest.length ? rest[0][0] : null;
            }
            return { sessions, active };
          });
          for (const id of drop) {
            fetch(`/api/sessions/${id}`, { method: "DELETE" }).catch(() => {});
          }
          ws.broadcast("sessions", { action: "batchDelete", ids: [...drop] });
        },

        clearThread: () => {
          const t = get().active;
          if (!t) return;
          updateSession(t, (s) => ({ ...s, messages: [] }));
          clearThreadOnServer(t);
          get().syncThread(t);
          void useTrace.getState().loadForThread(t);
          toast("已清空，开始新对话");
        },

        deleteMessage: (index: number) => {
          const t = get().active;
          if (!t) return;
          const sess = get().sessions[t];
          if (!sess) return;
          const msgs = sess.messages.slice();
          if (index < 0 || index >= msgs.length) return;
          // 保存被删除的消息用于撤销
          const removed: typeof msgs = [];
          // 删除用户消息时同时删除后面的 AI 回复（配对删除）
          if (msgs[index].role === "user" && index + 1 < msgs.length && msgs[index + 1].role === "assistant") {
            removed.push(msgs[index], msgs[index + 1]);
            msgs.splice(index, 2);
          } else {
            removed.push(msgs[index]);
            msgs.splice(index, 1);
          }
          updateSession(t, (s) => ({ ...s, messages: msgs }));
          get().syncThread(t);
          toast({
            msg: removed.length > 1 ? "已删除 2 条消息" : "已删除消息",
            actionLabel: "撤销",
            actionCb: () => {
              const cur = get().sessions[t];
              if (!cur) return;
              const restored = cur.messages.slice();
              restored.splice(index, 0, ...removed);
              updateSession(t, (s) => ({ ...s, messages: restored }));
              get().syncThread(t);
              toast("已恢复");
            },
          });
        },

        editAndResend: (index, newText) => {
          const t = get().active;
          if (!t) return;
          const text = newText.trim();
          if (!text) return;
          // 删除从 index 开始的所有消息（原用户消息 + 后续 AI 回复）
          updateSession(t, (s) => ({ ...s, messages: s.messages.slice(0, index) }));
          get().syncThread(t);
          // 用新文本发送
          setTimeout(() => get().send(text), 0);
        },

        setModel: (m, label) =>
          set((st) => ({
            settings: { ...st.settings, model: m },
            modelLabel: label ?? (st.modelLabel || m),
          })),

        // 启动时把聊天实际发出的 model 同步为配置里的 default_model，
        // 覆盖 localStorage 里可能残留的已失效模型 id（如已移除的裸 deepseek-v4-flash）。
        syncDefaultModel: async () => {
          try {
            const cfg = await fetchModelsConfig();
            const dm = cfg?.default_model;
            if (dm) {
              set((st) => ({
                settings: { ...st.settings, model: dm },
                modelLabel: resolveModelLabel(cfg, dm),
              }));
            }
          } catch {
            /* 后端不可达时静默降级，沿用已持久化/硬编码默认值 */
          }
        },

        addFiles: async (files) => {
          const list = Array.from(files);
          if (!list.length) return;
          const threadId = get().active || "default";
          // 先占位（立即显示上传中 chip），再逐个上传；上传中可 cancelUpload 中止
          const jobs: { key: number; file: File }[] = [];
          set((st) => {
            const pend = [...st.pendingUploads];
            for (const file of list) {
              const key = ++_uploadKey;
              pend.push({ key, name: file.name, size: file.size });
              jobs.push({ key, file });
            }
            return { pendingUploads: pend };
          });
          for (const { key, file } of jobs) {
            const ctrl = new AbortController();
            _uploadCtrls.set(key, ctrl);
            try {
              const uploaded = await uploadFile(file, threadId, ctrl.signal);
              _uploadCtrls.delete(key);
              set((st) => ({
                pendingUploads: st.pendingUploads.filter((p) => p.key !== key),
                attachments: [...st.attachments, ...uploaded],
              }));
              toast(`已上传 ${uploaded.length} 个文件`);
            } catch (e) {
              _uploadCtrls.delete(key);
              set((st) => ({ pendingUploads: st.pendingUploads.filter((p) => p.key !== key) }));
              // 用户主动取消：静默，不弹"上传失败"
              if (!(e instanceof DOMException && e.name === "AbortError")) {
                toast(`上传失败（${file.name}）：${e instanceof Error ? e.message : e}`);
              }
            }
          }
        },

        removeAttachment: (i) =>
          set((st) => ({ attachments: st.attachments.filter((_, idx) => idx !== i) })),

        cancelUpload: (key) => {
          _uploadCtrls.get(key)?.abort();
          _uploadCtrls.delete(key);
          set((st) => ({ pendingUploads: st.pendingUploads.filter((p) => p.key !== key) }));
        },

        send: async (raw) => {
    requestNotifyPermission();
          const text = raw.trim();
          const atts = get().attachments;
          if (get().pendingUploads.length) {
            toast("有文件上传中，请稍候…");
            return;
          }
          if ((!text && !atts.length) || get().busy) {
            if (get().busy) toast("正在处理中，请稍等…");
            return;
          }
          const t = get().active;
          if (!t) {
            toast("先新建一个会话");
            return;
          }
          // 纯文本沿用 string（兼容旧记录）；带附件时用 [text, attachment...] 数组
          let content: ChatMessage["content"] = text;
          if (atts.length) {
            const parts: ContentPart[] = [{ type: "text", text: text || "请处理我上传的文件" }];
            atts.forEach((f) => parts.push({ type: "attachment", file: f }));
            content = parts;
          }
          updateSession(t, (s) => ({
            ...s,
            messages: [...s.messages, { role: "user", content, id: _genMsgId() }],
            title: s.title === "新会话" ? (text || "文件分析").slice(0, 16) : s.title,
            ts: Date.now(),
          }));
          set({ attachments: [] });
          await doTurn(t, null);
        },

        resume: async (decision, note) => {
          if (get().busy) return;
          const t = get().active;
          if (!t) return;
          // 移除审批占位气泡，结果由本轮回执接管（/api/resume 返回一次性 JSON）
          updateSession(t, (s) => ({ ...s, messages: s.messages.filter((m) => !m.pending) }));
          const trimmed = note?.trim();
          await doTurn(t, { decision, note: trimmed || undefined });
        },

        stop: async () => {
          const ctrl = get().abortController;
          if (ctrl) {
            ctrl.abort();
          }
          try {
            await stopGeneration(get().active);
            toast("正在停止…");
          } catch (e) {
            toast("停止失败：" + (e instanceof Error ? e.message : e));
          }
        },

        setFeedback: (index, fb) => {
          const t = get().active;
          if (!t) return;
          let finalFb: "up" | "down" | undefined;
          updateSession(t, (s) => {
            const msgs = s.messages.slice();
            const m = msgs[index];
            if (!m || m.role !== "assistant") return s;
            finalFb = m.fb === fb ? undefined : fb;
            msgs[index] = { ...m, fb: finalFb };
            return { ...s, messages: msgs };
          });
          get().syncThread(t);
          // 服务端落库；取消反馈不打扰后端
          if (finalFb) {
            const m = get().sessions[t]?.messages[index];
            const content = typeof m?.content === "string" ? m.content : "";
            fetch("/api/feedback", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                thread_id: t,
                msg_index: index,
                verdict: finalFb,
                content,
                model: get().settings.model || "",
              }),
            }).catch(() => {});
          }
        },

        regenerate: async () => {
          if (get().busy) {
            toast("正在处理中，请稍等…");
            return;
          }
          const t = get().active;
          if (!t) return;
          const msgs = get().sessions[t]?.messages ?? [];
          // 截掉末尾连续的 assistant 消息，保留到最后一条 user 为止
          let end = msgs.length;
          while (end > 0 && msgs[end - 1].role === "assistant") end--;
          if (end === 0 || end === msgs.length) {
            toast("没有可重新生成的回复");
            return;
          }
          if (msgs.slice(end).some((m) => m.pending)) {
            toast("有待审批的操作，先处理后才能重新生成");
            return;
          }
          // 记录被截掉的最后一条 assistant 消息 id，传给后端做幂等/去重
          const regenFrom = msgs[end]?.id;
          updateSession(t, (st) => ({ ...st, messages: st.messages.slice(0, end), ts: Date.now() }));
          await doTurn(t, null, regenFrom ? { regenerateFrom: regenFrom } : undefined);
        },

        syncThread: (id) => {
          const s = get().sessions[id];
          if (!s) return;
          fetch("/api/sessions", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id, title: s.title, ts: s.ts, messages: s.messages }),
          }).catch(() => {});
        },

        hydrate: async () => {
          try {
            const res = await fetch("/api/sessions");
            if (!res.ok) return;
            const data = (await res.json()) as { threads?: Record<string, Session> };
            const threads = data.threads ?? {};
            const ids = Object.keys(threads);
            if (ids.length === 0) {
              // 服务端无数据：把本地 localStorage 上传做一次性迁移
              const local = get().sessions;
              for (const tid of Object.keys(local)) {
                const s = local[tid];
                await fetch("/api/sessions", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ id: tid, title: s.title, ts: s.ts, messages: s.messages }),
                }).catch(() => {});
              }
              return;
            }
            set((st) => {
              const merged: Record<string, Session> = { ...threads };
              // 保留本地已置顶标记
              for (const tid of Object.keys(merged)) {
                if (st.sessions[tid]?.pinned) merged[tid] = { ...merged[tid], pinned: true };
              }
              const active =
                st.active && merged[st.active]
                  ? st.active
                  : (ids.sort((a, b) => merged[b].ts - merged[a].ts)[0] ?? null);
              return { sessions: merged, active };
            });
          } catch {
            /* 后端不可达：静默降级为 localStorage */
          }
        },
      };
    },
    {
      name: STORE_KEY,
      storage: legacyStorage,
      partialize: (s) =>
        ({ sessions: s.sessions, active: s.active, settings: s.settings }) as PersistedState,
    },
  ),
);

/* 启动水合：从服务端拉取历史（服务端为权威源；首次把 localStorage 上传做迁移）。
   后端不可达时静默降级为 localStorage。 */
if (typeof window !== "undefined") {
  void useConsole.getState().hydrate();
}

/** 会话列表：按最近活跃倒序 */
export const sessionsSorted = (s: ConsoleState): [string, Session][] =>
  Object.entries(s.sessions).sort((a, b) => b[1].ts - a[1].ts);

/* ================= 控制台主状态（会话 / 消息 / 发送流程） =================
   localStorage 键沿用旧版 synapse_console_v2 且保持完全相同的 JSON 形状，
   老用户刷新后历史会话可直接继承。 */

import { create } from "zustand";
import { persist, type PersistStorage } from "zustand/middleware";
import {
  clearThreadOnServer,
  delJson,
  fetchModelsConfig,
  getJson,
  postJson,
  stopGeneration,
  toWireMessages,
  uploadFile,
} from "../lib/api";
import { runTurn } from "../lib/sse";
import type { ChatMessage, ContentPart, ModelsConfig, PendingUpload, PersistedState, Session, TraceEvent, UploadedFile } from "../types";
import { notify, requestNotifyPermission } from "../lib/notify";
import { ws } from "../lib/ws";
import { toast } from "./ui";
import { useTrace } from "./trace";
import { compactTurnTrace } from "../lib/executionGraph";
import { useUsage } from "../store/usage";

const STORE_KEY = "synapse_console_v2";
/** 前端不再硬编码默认模型：空 = 请求不带 model 字段，由后端按 models.json 的
 *  default_model 解析（后端唯一真源）。启动时 syncDefaultModel 会再把配置值写进来。 */
const DEFAULT_MODEL = "";

/** 把模型 id 解析为可读显示名（label → model → id），全 UI 统一口径，避免各组件显示不一致 */
function resolveModelLabel(cfg: ModelsConfig | null, id: string): string {
  if (!id) return "未配置模型";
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
/* ---------- syncThread 失败重试队列 ----------
   网络抖动/后端重启瞬间 syncThread 失败时，消息只存在 localStorage。
   失败的会话进入重试队列，指数退避（2s/4s/8s）最多重试 3 次；
   网络恢复（onReconnected）时立即冲刷全部待重试项。 */
interface _SyncRetryItem {
  session: Session;
  action: string;
  timer: number | null;
}
const _syncRetry = new Map<string, _SyncRetryItem>();
const _syncRequests = new Map<string, symbol>();
const _sessionDeletes = new Map<string, Promise<{ restore_token?: string }>>();
let _hydrateGeneration = 0;
/** 消息级墓碑：deleteMessage 删除的消息 id 集合（undo 时清除），避免 undo 后再次 sync 又被删 */
const _msgTombstones = new Set<string>();
const _SYNC_MAX_RETRY = 3;
const _SYNC_BASE_DELAY = 2000;

/* ---------- 会话同步元数据（localStorage 持久化） ----------
   pending：本地创建/改动后**从未被服务端 200 确认**的会话 id（典型：离线新建）。
            hydrate 时即使服务端列表没有它也必须保留并补传，不能当"远端已删"丢掉。
   tombstones：本地已删除的会话 id。hydrate 发现服务端仍存在（上次 DELETE 失败）
            则补删；并集合并不允许把这些 id 从本地重新"复活"上传。
   2026-09-11：修复并集合并导致的跨标签删除复活。 */
const SYNC_META_KEY = "synapse_console_sync_v1";
const TOMB_CAP = 500;

interface _SyncMeta { pending: string[]; tombstones: string[] }

function _readSyncMeta(): _SyncMeta {
  try {
    const raw = localStorage.getItem(SYNC_META_KEY);
    if (raw) {
      const m = JSON.parse(raw);
      return {
        pending: Array.isArray(m?.pending) ? m.pending : [],
        tombstones: Array.isArray(m?.tombstones) ? m.tombstones : [],
      };
    }
  } catch { /* 损坏按空处理，下次写入自愈 */ }
  return { pending: [], tombstones: [] };
}

function _writeSyncMeta(m: _SyncMeta) {
  try { localStorage.setItem(SYNC_META_KEY, JSON.stringify(m)); } catch { /* 配额满：重试队列仍在内存兜底 */ }
}

function _markPending(id: string) {
  const m = _readSyncMeta();
  if (!m.pending.includes(id)) { m.pending.push(id); _writeSyncMeta(m); }
}

function _clearPending(id: string) {
  const m = _readSyncMeta();
  if (m.pending.includes(id)) {
    m.pending = m.pending.filter((x) => x !== id);
    _writeSyncMeta(m);
  }
}

function _addTombstone(id: string) {
  _cancelSessionSync(id);
  const m = _readSyncMeta();
  m.pending = m.pending.filter((x) => x !== id);
  m.tombstones = [id, ...m.tombstones.filter((x) => x !== id)].slice(0, TOMB_CAP);
  _writeSyncMeta(m);
}

function _removeTombstone(id: string) {
  const m = _readSyncMeta();
  m.tombstones = m.tombstones.filter((x) => x !== id);
  _writeSyncMeta(m);
}

function _cancelSessionSync(id: string) {
  const retry = _syncRetry.get(id);
  if (retry?.timer != null) clearTimeout(retry.timer);
  _syncRetry.delete(id);
  _syncRequests.delete(id);
}

function _scheduleSyncRetry(id: string, session: Session, action: string, attempt: number) {
  const retry: _SyncRetryItem = { session, action, timer: null };
  if (attempt <= _SYNC_MAX_RETRY) {
    retry.timer = window.setTimeout(() => {
      if (_syncRetry.get(id) === retry) void _doSyncThread(id, session, action, attempt);
    }, _SYNC_BASE_DELAY * Math.pow(2, attempt - 1));
  }
  _syncRetry.set(id, retry);
}

export function _flushSyncRetry() {
  for (const [id, item] of Array.from(_syncRetry)) {
    void _doSyncThread(id, item.session, item.action);
  }
}

interface SessionSaveResult { status?: "saved" | "stale" | "deleted"; thread?: Session }

function _deleteOnServer(id: string) {
  const existing = _sessionDeletes.get(id);
  if (existing) return existing;
  const request = delJson<{ restore_token?: string }>(`/api/sessions/${encodeURIComponent(id)}`)
    .then((result) => {
      _hydrateGeneration += 1;
      _removeTombstone(id);
      return result;
    })
    .finally(() => _sessionDeletes.delete(id));
  _sessionDeletes.set(id, request);
  return request;
}

async function _doSyncThread(id: string, s: Session, action: string, attempt = 0) {
  _cancelSessionSync(id);
  if (!useConsole.getState().sessions[id] || _readSyncMeta().tombstones.includes(id)) return;
  const request = Symbol(id);
  _syncRequests.set(id, request);
  _markPending(id);
  try {
    const result = await postJson<SessionSaveResult>("/api/sessions", {
      id, title: s.title, ts: s.ts, messages: s.messages,
    });
    if (_syncRequests.get(id) !== request) return;
    _clearPending(id);
    if (result.status === "deleted") {
      void useConsole.getState().hydrate();
      return;
    }
    if (result.status === "stale" && result.thread) {
      const thread = result.thread;
      useConsole.setState((st) => {
        const current = st.sessions[id];
        if (!current || current.ts !== s.ts || current.messages !== s.messages) return st;
        return { sessions: { ...st.sessions, [id]: { ...current, ...thread } } };
      });
      return;
    }
    ws.broadcast("sessions", { action, id });
  } catch {
    if (_syncRequests.get(id) === request && useConsole.getState().sessions[id]) {
      _scheduleSyncRetry(id, s, action, attempt + 1);
    }
  } finally {
    if (_syncRequests.get(id) === request) _syncRequests.delete(id);
  }
}

function _syncAndBroadcast(id: string, action: string) {
  const current = useConsole.getState();
  const session = current.sessions[id];
  if (!session) return;
  const snapshot = { ...session, ts: Math.max(Date.now(), (session.ts || 0) + 1) };
  useConsole.setState({ sessions: { ...current.sessions, [id]: snapshot } });
  void _doSyncThread(id, snapshot, action);
}

interface ConsoleState extends PersistedState {
  /** 正在生成中的会话 id 集合：按会话维度记录 busy，支持跨会话并行发送 */
  busyThreads: Set<string>;
  attachments: UploadedFile[];
  /** 上传中占位（选中即显示，上传完成转 attachments，可取消） */
  pendingUploads: PendingUpload[];
  /** 每个会话独立的 AbortController（stop 只中止指定会话，不影响其他并行生成） */
  abortControllers: Record<string, AbortController>;

  /* 会话 */
  newSession: () => void;
  switchSession: (id: string) => void;
  delSession: (id: string) => void;
  renameSession: (id: string, title: string) => void;
  togglePin: (id: string) => void;
  setSessionTag: (id: string, tag: string | null) => void;
  batchDel: (ids: string[]) => void;
  clearThread: () => Promise<void>;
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
  /** 分页游标：会话列表"加载更多"骨架（当前为全量加载，预留游标） */
  sessionsCursor: string | null;
  /** 加载更多会话（骨架：分页 API 已存在，UI 闭环后续接） */
  loadMoreSessions: () => void;

  /* 附件 */
  addFiles: (files: FileList | File[]) => Promise<void>;
  removeAttachment: (i: number) => void;
  /** 取消上传中文件（abort 请求 + 移除占位） */
  cancelUpload: (key: number) => void;

  /* 发送 / 审批 / 停止 */
  send: (text: string, mode?: "ask" | "code") => Promise<void>;
  resume: (decision: "approve" | "reject", note: string, messageId: string) => Promise<void>;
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
  // pagehide 比 beforeunload 在移动端/刷新场景更可靠，双保险
  window.addEventListener("pagehide", _flushLsWrite);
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

      const requireModel = () => {
        if (get().settings.model) return true;
        toast("请先在设置的模型页面配置并选择模型，再发送消息");
        return false;
      };

      const updateSession = (id: string, fn: (s: Session) => Session) =>
        set((st) => {
          const sess = st.sessions[id];
          if (!sess) return st;
          return { sessions: { ...st.sessions, [id]: fn(sess) } };
        });

      const pushMsg = (id: string, msg: Omit<ChatMessage, "id">) => {
        const messageId = _genMsgId();
        updateSession(id, (s) => ({
          ...s, messages: [...s.messages, { ...msg, id: messageId, ts: msg.ts ?? Date.now() }],
        }));
        return messageId;
      };

      const patchLast = (id: string, patch: Partial<ChatMessage>) =>
        updateSession(id, (s) => {
          if (!s.messages.length) return s;
          const msgs = s.messages.slice();
          msgs[msgs.length - 1] = { ...msgs[msgs.length - 1], ...patch };
          return { ...s, messages: msgs };
        });

      const replaceLast = (id: string, msg: Omit<ChatMessage, "id">) =>
        updateSession(id, (s) => {
          const msgs = s.messages.slice();
          if (msgs.length) {
            const oldId = msgs[msgs.length - 1].id;
            msgs[msgs.length - 1] = oldId ? { ...msg, id: oldId } : { ...msg, id: _genMsgId() };
          } else {
            msgs.push({ ...msg, id: _genMsgId() });
          }
          return { ...s, messages: msgs };
        });

      /** 跑一轮：resumeOpt 为空走 /api/chat，否则走 /api/resume（审批回执，非流式） */
      const doTurn = async (
        threadId: string,
        resumeOpt: { decision: string; note?: string; approvalId?: string; messageId: string } | null,
    opts?: { regenerateFrom?: string },
    mode: "ask" | "code" = "code",
      ) => {
        if (!requireModel()) return;
        const trace = useTrace.getState();
        // P2-2：本轮事件就地缓冲——切会话后 trace.events 会被清空重灌，
        // 不能再用「全局 events.length」当切片起点，否则本轮用量静默丢失。
        const turnEvents: TraceEvent[] = [];
        const turnTrace: TraceEvent[] = [];
        const turnStart = Date.now();
        const controller = new AbortController();
        set((st) => ({
          busyThreads: new Set(st.busyThreads).add(threadId),
          abortControllers: { ...st.abortControllers, [threadId]: controller },
        }));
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
        if (resumeOpt) {
          body.decision = resumeOpt.decision;
          body.note = resumeOpt.note;
          body.approval_id = resumeOpt.approvalId;
        }
        if (opts?.regenerateFrom) body.regenerate_from = opts.regenerateFrom;
        body.mode = mode;
        const url = resumeOpt ? "/api/resume" : "/api/chat";

        // 流式占位气泡：token 到达后原地增长，不重排整个列表
        const placeholderId = pushMsg(threadId, { role: "assistant", content: "", streaming: true, tools: [], step_count: 0 });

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
            // 轨迹真·实时：SSE 推送的事件直接进 trace store（轮询降为兜底）；
            // 同时并入本轮本地缓冲（与 activeThread 解耦，切会话后用量仍可聚合）
            onTrace: (evs) => {
              turnEvents.push(...evs);
              useTrace.getState().ingestTrace(evs);
              turnTrace.push(...compactTurnTrace(evs, threadId));
              patchLast(threadId, { execution_trace: [...turnTrace] });
            },
          }, controller.signal);
          cancelFlush();
          cancelThinking();

          if (resumeOpt) {
            updateSession(threadId, (s) => ({
              ...s, messages: s.messages.filter((m) => m.id !== resumeOpt.messageId),
            }));
          }
          if (result.kind === "pending") {
            replaceLast(threadId, {
              role: "assistant",
              content: "",
              pending: true,
              tool_call: result.tool_call,
              approval_id: result.approval_id,
            });
          } else {
            persistTurn = !result.approval_closed;
            const tools = useTrace.getState().toolBuffer.map((ev) => ({
              name: ev.tool.name,
              args: ev.tool.args,
              ok: !!ev.tool.ok,
              dur: ev.dur,
            }));
            const finalContent = result.stopped ? "⏹ 已停止生成" : (result.reply || flushText);
            // 防御：模型未产出任何文本时，给用户明确提示而非空气泡
            const displayContent = finalContent || (result.step_count > 0
              ? `（本轮执行了 ${result.step_count} 步，但模型未产出最终文本。可追问「总结结果」或重发。）`
              : "（模型未返回内容，请重试。）");
            replaceLast(threadId, {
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
              // 长任务陪伴感：页面在后台时完成 → 标题闪烁 + 桌面通知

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
          if (resumeOpt) {
            persistTurn = false;
            updateSession(threadId, (s) => ({
              ...s, messages: s.messages.filter((m) => m.id !== placeholderId),
            }));
            toast("未收到审批回执，可以在审批卡上重试");
          } else if (err instanceof DOMException && err.name === "AbortError") {
            // 用户主动点击停止
            replaceLast(threadId, { role: "assistant", content: "⏹ 已停止生成", stopped: true });
          } else {
            const raw = err instanceof Error ? err.message : String(err);
            const friendly = raw.includes("Failed to fetch") || raw.includes("NetworkError")
              ? "网络连接中断"
              : raw.includes("timeout") || raw.includes("超时")
              ? "响应超时，服务可能繁忙"
              : raw;
            // 断线 UX：保留已生成的部分，明确告知连接中断
            const partial = typeof flushText === "string" ? flushText : "";
            replaceLast(threadId, {
              role: "assistant",
              streaming: false,
              content: (partial ? partial + "\n\n" : "") +
                "⚠️ " + friendly + "。已生成的部分已保留，可检查服务后重新发送。",
            });
            notify("error", friendly);
          }
        }

        if (persistTurn) {
          if (turnTrace.length) patchLast(threadId, { execution_trace: turnTrace });
          _syncAndBroadcast(threadId, "updated");
        }
        await useTrace.getState().stopPoll(threadId);
        set((st) => {
          const busyThreads = new Set(st.busyThreads);
          busyThreads.delete(threadId);
          const abortControllers = { ...st.abortControllers };
          delete abortControllers[threadId];
          return { busyThreads, abortControllers };
        });
      };

      /* ---------- 对外 actions ---------- */

      return {
        sessions: {},
        active: null,
        settings: { model: DEFAULT_MODEL, groups: [] },
        // syncDefaultModel 返回前也明确显示未配置状态，避免误以为已有默认模型
        modelLabel: "未配置模型",
        busyThreads: new Set<string>(),
        attachments: [],
        pendingUploads: [],
        abortControllers: {},
        sessionsCursor: null,
        loadMoreSessions: () => {
          // 骨架：分页 API（fetchReplays / collab getMessages）已存在，
          // 会话列表当前全量加载；后续接"加载更多"时在此推进 sessionsCursor。
        },

        newSession: () => {
          const id = "t" + Date.now().toString(36);
          set((st) => ({
            sessions: { ...st.sessions, [id]: { title: "新会话", messages: [], ts: Date.now() } },
            active: id,
          }));
          // 服务端确认前标记 pending：离线/后端重启期间新建的会话，hydrate 不会丢弃
          _markPending(id);
          void useTrace.getState().loadForThread(id);
          toast("已新建会话 ✨");
          // 落盘成功后再通知其他标签页（离线时由 pending/重试队列保证最终一致）
          _syncAndBroadcast(id, "create");
        },

        switchSession: (id) => {
          // 不拦截 busy：doTurn 内所有消息写入都按 threadId 显式落库，
          // 与 active 无关，切走后后台那轮仍安全写完自己的线程。
          // 否则生成中(或卡死)点旧会话会被永久拦下，只剩"处理中"提示、无法查看。
          set({ active: id });
          void useTrace.getState().loadForThread(id);
        },

        delSession: (id) => {
          const backup = get().sessions[id];
          const wasActive = get().active === id;
          const wasUnsynced = _readSyncMeta().pending.includes(id);
          // P2-6：删除正在生成的会话时同步中止后台请求，避免流式写入白跑
          const ctrl = get().abortControllers[id];
          if (ctrl) {
            try { ctrl.abort(); } catch { /* 已 abort 过则忽略 */ }
          }
          set((st) => {
            const sessions = { ...st.sessions };
            delete sessions[id];
            let active = st.active;
            if (active === id) {
              const rest = Object.entries(sessions).sort((a, b) => b[1].ts - a[1].ts);
              active = rest.length ? rest[0][0] : null;
            }
            const busyThreads = new Set(st.busyThreads);
            busyThreads.delete(id);
            const abortControllers = { ...st.abortControllers };
            delete abortControllers[id];
            return { sessions, active, busyThreads, abortControllers };
          });
          // P2-12：回收该会话的 trace 去重指纹桶，避免只增不减
          try { useTrace.getState().clearThread(id); } catch { /* 旧 store 无该方法时忽略 */ }
          // tombstone：DELETE 失败时由后续 hydrate 补删，并防止并集合并把它复活
          _addTombstone(id);
          _deleteOnServer(id)
            .then(({ restore_token }) => {
              ws.broadcast("sessions", { action: "delete", id });
              if (!backup) return;
              toast({
                msg: "已删除会话",
                actionLabel: "撤销",
                actionCb: async () => {
                  const snapshot = { ...backup, ts: Math.max(Date.now(), (backup.ts || 0) + 1) };
                  try {
                    const result = await postJson<SessionSaveResult>("/api/sessions", {
                      id, title: snapshot.title, ts: snapshot.ts, messages: snapshot.messages, restore_token,
                    });
                    if (result.status === "deleted") {
                      toast("此会话的撤销已失效");
                      return;
                    }
                    _hydrateGeneration += 1;
                    set((st) => ({
                      sessions: { ...st.sessions, [id]: { ...snapshot, ...result.thread } },
                      active: wasActive ? id : st.active,
                    }));
                    ws.broadcast("sessions", { action: "create", id });
                    toast("已恢复会话");
                  } catch {
                    toast("恢复会话失败，请检查连接后重试");
                  }
                },
              });
            })
            .catch(() => {
              // 失败回滚：恢复会话到本地状态
              if (backup) {
                set((st) => ({
                  sessions: { ...st.sessions, [id]: backup },
                  active: wasActive ? id : st.active,
                }));
              }
              _removeTombstone(id);
              if (backup && wasUnsynced) void _doSyncThread(id, backup, "updated");
              toast("删除会话失败，请重试");
            });
        },

        renameSession: (id, title) => {
          const t = title.trim();
          if (!t) return;
          updateSession(id, (s) => ({ ...s, title: t.slice(0, 40) }));
          _syncAndBroadcast(id, "rename");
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
          const deletions = [...drop].map((id) => {
            _addTombstone(id);
            get().abortControllers[id]?.abort();
            return _deleteOnServer(id);
          });
          void Promise.allSettled(deletions).then((results) => {
            const failed = results.filter((result) => result.status === "rejected").length;
            if (failed) toast(`部分会话删除失败（${failed} 个），刷新后重试`);
            if (failed < drop.size) ws.broadcast("sessions", { action: "batchDelete" });
          });
        },

        clearThread: async () => {
          const t = get().active;
          if (!t) return;
          try {
            get().abortControllers[t]?.abort();
            await clearThreadOnServer(t);
          } catch {
            toast("清空失败，历史消息已保留，请重试");
            return;
          }
          updateSession(t, (s) => ({ ...s, messages: [] }));
          // 落盘成功后再广播：其他标签页 hydrate 才能看到已清空（2026-09-11 多标签同步）
          _syncAndBroadcast(t, "clear");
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
          // 消息级墓碑：记录被删消息 id，undo 时清除，避免 undo 后再次 sync 又被删除
          const removedIds = removed.map((m) => m.id).filter(Boolean) as string[];
          _msgTombstones.add(removedIds.join(","));
          updateSession(t, (s) => ({ ...s, messages: msgs }));
          _syncAndBroadcast(t, "messages");
          toast({
            msg: removed.length > 1 ? "已删除 2 条消息" : "已删除消息",
            actionLabel: "撤销",
            actionCb: () => {
              const cur = get().sessions[t];
              if (!cur) return;
              // undo：清除墓碑，恢复消息后再次 sync
              _msgTombstones.delete(removedIds.join(","));
              const restored = cur.messages.slice();
              restored.splice(index, 0, ...removed);
              updateSession(t, (s) => ({ ...s, messages: restored }));
              _syncAndBroadcast(t, "messages");
              toast("已恢复");
            },
          });
        },

        editAndResend: (index, newText) => {
          const t = get().active;
          if (!t) return;
          if (get().busyThreads.has(t)) {
            toast("正在生成中，请先停止后再编辑重发");
            return;
          }
          const text = newText.trim();
          if (!text) return;
          if (!requireModel()) return;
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
            } else {
              set((st) => ({
                settings: { ...st.settings, model: "" },
                modelLabel: "未配置模型",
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
                const raw = e instanceof Error ? e.message : String(e);
                const friendly = raw.includes("Failed to fetch") || raw.includes("NetworkError")
                  ? "网络连接失败，请检查服务是否运行"
                  : raw.includes("413") || raw.includes("too large")
                  ? "文件过大，请压缩后重试"
                  : raw;
                toast(`上传失败（${file.name}）：${friendly}`);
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

        send: async (raw, mode = "code") => {
    requestNotifyPermission();
          const text = raw.trim();
          const atts = get().attachments;
          if (get().pendingUploads.length) {
            toast("有文件上传中，请稍候…");
            return;
          }
          const t = get().active;
          if (!t) {
            toast("先新建一个会话");
            return;
          }
          // 只拦截「目标会话自身」的生成，其他会话在跑不阻塞跨会话并行发送
          if (!text && !atts.length) return;
          if (!requireModel()) return;
          if (get().busyThreads.has(t)) {
            toast("当前会话正在生成中");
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
          await doTurn(t, null, undefined, mode);
        },

        resume: async (decision, note, messageId) => {
          const t = get().active;
          if (!t) return;
          if (get().busyThreads.has(t)) return;
          if (!requireModel()) return;
          const approval = get().sessions[t]?.messages.find((m) => m.id === messageId && m.pending);
          if (!approval) return;
          await doTurn(t, { decision, note: note.trim() || undefined, approvalId: approval.approval_id, messageId });
        },

        stop: async () => {
          const t = get().active;
          const ctrl = t ? get().abortControllers[t] : undefined;
          if (ctrl) {
            ctrl.abort();
          }
          // abort 已生效，stopGeneration 仅为通知后端；其失败不影响"已停止"的事实
          try {
            if (t) await stopGeneration(t);
          } catch { /* 后端可能因流已断开而报错，忽略 */ }
          toast("已发送停止信号");
        },

        setFeedback: (index, fb) => {
          const t = get().active;
          if (!t) return;
          // 快照原 fb 用于失败回滚
          const prevFb = get().sessions[t]?.messages[index]?.fb;
          let finalFb: "up" | "down" | undefined;
          updateSession(t, (s) => {
            const msgs = s.messages.slice();
            const m = msgs[index];
            if (!m || m.role !== "assistant") return s;
            finalFb = m.fb === fb ? undefined : fb;
            msgs[index] = { ...m, fb: finalFb };
            return { ...s, messages: msgs };
          });
          // 反馈状态多标签同步：落盘成功后广播（取消反馈也同步，避免另一标签仍显示旧标记）
          _syncAndBroadcast(t, "feedback");
          // 服务端落库；取消反馈不打扰后端
          if (finalFb) {
            const m = get().sessions[t]?.messages[index];
            const content = typeof m?.content === "string" ? m.content : "";
            postJson<{ ok?: boolean }>("/api/feedback", {
              thread_id: t,
              msg_index: index,
              verdict: finalFb,
              content,
              model: get().settings.model || "",
            }).catch(() => {
              // 失败回滚本地点赞状态 + 提示
              updateSession(t, (s) => {
                const msgs = s.messages.slice();
                if (msgs[index]) msgs[index] = { ...msgs[index], fb: prevFb };
                return { ...s, messages: msgs };
              });
              toast("反馈提交失败，请重试");
            });
          }
        },

        regenerate: async () => {
          const t = get().active;
          if (!t) return;
          if (get().busyThreads.has(t)) {
            toast("当前会话正在生成中，请稍等…");
            return;
          }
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
          if (!requireModel()) return;
          // 记录被截掉的最后一条 assistant 消息 id，传给后端做幂等/去重
          const regenFrom = msgs[end]?.id;
          updateSession(t, (st) => ({ ...st, messages: st.messages.slice(0, end), ts: Date.now() }));
          ws.broadcast('sessions', { action: 'regenerate', id: t });
          await doTurn(t, null, regenFrom ? { regenerateFrom: regenFrom } : undefined);
        },

        syncThread: (id) => {
          _syncAndBroadcast(id, "updated");
        },

        hydrate: async () => {
          const generation = ++_hydrateGeneration;
          try {
            const data = await getJson<{ threads?: Record<string, Session>; deleted_ids?: string[] }>("/api/sessions");
            if (generation !== _hydrateGeneration) return;
            const meta = _readSyncMeta();
            const deleted = new Set(data.deleted_ids ?? []);
            const serverThreads: Record<string, Session> = { ...(data.threads ?? {}) };
            for (const tid of meta.tombstones) {
              delete serverThreads[tid];
              if (deleted.has(tid)) _removeTombstone(tid);
              else void _deleteOnServer(tid).catch(() => {});
            }
            for (const tid of deleted) {
              delete serverThreads[tid];
              _cancelSessionSync(tid);
              _clearPending(tid);
              get().abortControllers[tid]?.abort();
            }
            const prevActive = get().active;
            const merged: Record<string, Session> = { ...serverThreads };
            const toUpload: string[] = [];
            for (const tid of Object.keys(get().sessions)) {
              if (deleted.has(tid) || meta.tombstones.includes(tid)) continue;
              const local = get().sessions[tid];
              if (get().busyThreads.has(tid)) {
                merged[tid] = local;
                continue;
              }
              if (merged[tid]) {
                if (meta.pending.includes(tid) && local.ts > (merged[tid].ts || 0)) {
                  merged[tid] = local;
                  toUpload.push(tid);
                }
              } else if (meta.pending.includes(tid)) {
                // 服务端缺失但本地从未被服务端确认（离线新建）：保留并补传。
                merged[tid] = get().sessions[tid];
                toUpload.push(tid);
              } else {
                // 服务器没有删除记录时，仍可从本地缓存恢复缺失的历史分片。
                const localSess = get().sessions[tid];
                const hasContent = Array.isArray(localSess?.messages) && localSess.messages.length > 0;
                // active 会话即使空也保留（新会话刚建还没发消息），否则会触发"会话不可用"误报
                if (hasContent || tid === prevActive) {
                  merged[tid] = localSess;
                  toUpload.push(tid);
                }
              }
            }
            // 置顶是纯本地展示标记，合入后保留
            for (const tid of Object.keys(merged)) {
              if (get().sessions[tid]?.pinned) merged[tid] = { ...merged[tid], pinned: true };
            }
            const mostRecent =
              Object.keys(merged).sort((a, b) => (merged[b].ts || 0) - (merged[a].ts || 0))[0] ?? null;
            const newActive = prevActive && merged[prevActive] ? prevActive : mostRecent;
            set({ sessions: merged, active: newActive });
            for (const tid of toUpload) {
              if (!_syncRequests.has(tid) && !_syncRetry.has(tid)) {
                void _doSyncThread(tid, merged[tid], "updated");
              }
            }
            // active 会话在服务端消失而被自动切换时明确告知（hydrate 会被多标签
            // 广播频繁调用，仅在真实切换时提示一次），避免用户误以为会话丢了
            if (prevActive && prevActive !== newActive) {
              toast("当前会话已不可用（可能已在其他标签页/设备删除），已切换到最近会话");
            }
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

/* 启动水合：从服务端拉取历史（服务端为权威源）。后端不可达时静默降级为 localStorage。
   首次运行新同步逻辑（无 meta 键）：把既有 localStorage 会话全部标记为 pending，
   保留旧版"服务端为空→上传本地"的一次性迁移；此后服务端权威，缺失即视为已删除。 */
if (typeof window !== "undefined") {
  if (localStorage.getItem(SYNC_META_KEY) === null) {
    _writeSyncMeta({ pending: Object.keys(useConsole.getState().sessions), tombstones: [] });
  }
  void useConsole.getState().hydrate();
}

/** 会话列表：按最近活跃倒序 */
export const sessionsSorted = (s: ConsoleState): [string, Session][] =>
  Object.entries(s.sessions).sort((a, b) => b[1].ts - a[1].ts);

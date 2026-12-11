/* ================= 控制台主状态（会话 / 消息 / 发送流程） =================
   localStorage 键沿用旧版 synapse_console_v2 且保持完全相同的 JSON 形状，
   老用户刷新后历史会话可直接继承。 */

import { create } from "zustand";
import { persist } from "zustand/middleware";
import {
  clearThreadOnServer,
  fetchModelsConfig,
  getJson,
  postJson,
  stopGeneration,
  uploadFile,
} from "../lib/api";
import { requestNotifyPermission } from "../lib/notify";
import { ws } from "../lib/ws";
import type { ChatMessage, ContentPart, PendingUpload, PersistedState, Session, UploadedFile } from "../types";
import { useTrace } from "./trace";
import { toast } from "./ui";
import {
  DEFAULT_MODEL,
  STORE_KEY,
  genMsgId,
  legacyStorage,
  nextUploadKey,
  resolveModelLabel,
  uploadCtrls,
} from "./console/storage";
import {
  SYNC_META_KEY,
  addTombstone,
  bindSyncStore,
  bumpHydrateGeneration,
  cancelSessionSync,
  clearPending,
  deleteOnServer,
  doSyncThread,
  flushSyncRetry,
  isCurrentHydrateGeneration,
  markPending,
  msgTombstones,
  readSyncMeta,
  removeTombstone,
  syncAndBroadcast,
  syncRequests,
  syncRetry,
  writeSyncMeta,
  type SessionSaveResult,
} from "./console/sync";
import { executeConsoleTurn, type ResumeOption } from "./console/turn";

export const _flushSyncRetry = flushSyncRetry;

interface ConsoleState extends PersistedState {
  /** 正在生成中的会话 id 集合：按会话维度记录 busy，支持跨会话并行发送 */
  busyThreads: Set<string>;
  attachments: UploadedFile[];
  /** 上传中占位（选中即显示，上传完成转 attachments，可取消） */
  pendingUploads: PendingUpload[];
  /** 每个会话独立的 AbortController（stop 只中止指定会话，不影响其他并行生成） */
  abortControllers: Record<string, AbortController>;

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

  addFiles: (files: FileList | File[]) => Promise<void>;
  removeAttachment: (idx: number) => void;
  /** 取消上传中文件（abort 请求 + 移除占位） */
  cancelUpload: (key: number) => void;

  send: (text: string, mode?: "ask" | "code") => Promise<void>;
  resume: (decision: "approve" | "reject", note: string, messageId: string) => Promise<void>;
  stop: () => Promise<void>;

  /** 消息反馈：点赞/点踩（同值再点取消），立即 syncThread 持久化 */
  setFeedback: (index: number, fb: "up" | "down") => void;
  /** 重新生成：截掉末尾 assistant 回复，基于原上下文重跑一轮 */
  regenerate: () => Promise<void>;
}

export const useConsole = create<ConsoleState>()(
  persist(
    (set, get) => {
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
        const messageId = genMsgId();
        updateSession(id, (s) => ({
          ...s,
          messages: [...s.messages, { ...msg, id: messageId, ts: msg.ts ?? Date.now() }],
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
            msgs[msgs.length - 1] = oldId ? { ...msg, id: oldId } : { ...msg, id: genMsgId() };
          } else {
            msgs.push({ ...msg, id: genMsgId() });
          }
          return { ...s, messages: msgs };
        });

      const turnHelpers = {
        requireModel,
        getModel: () => get().settings.model,
        getSession: (id: string) => get().sessions[id],
        updateSession,
        pushMsg,
        patchLast,
        replaceLast,
        markBusy: (threadId: string, controller: AbortController) =>
          set((st) => ({
            busyThreads: new Set(st.busyThreads).add(threadId),
            abortControllers: { ...st.abortControllers, [threadId]: controller },
          })),
        clearBusy: (threadId: string) =>
          set((st) => {
            const busyThreads = new Set(st.busyThreads);
            busyThreads.delete(threadId);
            const abortControllers = { ...st.abortControllers };
            delete abortControllers[threadId];
            return { busyThreads, abortControllers };
          }),
      };

      const doTurn = (
        threadId: string,
        resumeOpt: ResumeOption | null,
        opts?: { regenerateFrom?: string },
        mode: "ask" | "code" = "code",
      ) => executeConsoleTurn(turnHelpers, threadId, resumeOpt, opts, mode);

      return {
        sessions: {},
        active: null,
        settings: { model: DEFAULT_MODEL, groups: [] },
        modelLabel: "未配置模型",
        busyThreads: new Set<string>(),
        attachments: [],
        pendingUploads: [],
        abortControllers: {},
        sessionsCursor: null,
        loadMoreSessions: () => {},

        newSession: () => {
          const id = "t" + Date.now().toString(36);
          set((st) => ({
            sessions: { ...st.sessions, [id]: { title: "新会话", messages: [], ts: Date.now() } },
            active: id,
          }));
          markPending(id);
          void useTrace.getState().loadForThread(id);
          toast("已新建会话 ✨");
          syncAndBroadcast(id, "create");
        },

        switchSession: (id) => {
          set({ active: id });
          void useTrace.getState().loadForThread(id);
        },

        delSession: (id) => {
          const backup = get().sessions[id];
          const wasActive = get().active === id;
          const wasUnsynced = readSyncMeta().pending.includes(id);
          const ctrl = get().abortControllers[id];
          if (ctrl) {
            try {
              ctrl.abort();
            } catch {
              /* 已 abort 过则忽略 */
            }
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
          try {
            useTrace.getState().clearThread(id);
          } catch {
            /* 旧 store 无该方法时忽略 */
          }
          addTombstone(id);
          deleteOnServer(id)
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
                      id,
                      title: snapshot.title,
                      ts: snapshot.ts,
                      messages: snapshot.messages,
                      restore_token,
                    });
                    if (result.status === "deleted") {
                      toast("此会话的撤销已失效");
                      return;
                    }
                    bumpHydrateGeneration();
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
              if (backup) {
                set((st) => ({
                  sessions: { ...st.sessions, [id]: backup },
                  active: wasActive ? id : st.active,
                }));
              }
              removeTombstone(id);
              if (backup && wasUnsynced) void doSyncThread(id, backup, "updated");
              toast("删除会话失败，请重试");
            });
        },

        renameSession: (id, title) => {
          const t = title.trim();
          if (!t) return;
          updateSession(id, (s) => ({ ...s, title: t.slice(0, 40) }));
          syncAndBroadcast(id, "rename");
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
            addTombstone(id);
            get().abortControllers[id]?.abort();
            return deleteOnServer(id);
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
          updateSession(t, (s) => ({ ...s, title: "新会话", messages: [] }));
          syncAndBroadcast(t, "clear");
          useTrace.getState().clearThread(t);
          useTrace.setState({ events: [], toolBuffer: [] });
          toast("已清空，开始新对话");
        },

        deleteMessage: (index: number) => {
          const t = get().active;
          if (!t) return;
          const sess = get().sessions[t];
          if (!sess) return;
          const msgs = sess.messages.slice();
          if (index < 0 || index >= msgs.length) return;
          const removed: typeof msgs = [];
          if (msgs[index].role === "user" && index + 1 < msgs.length && msgs[index + 1].role === "assistant") {
            removed.push(msgs[index], msgs[index + 1]);
            msgs.splice(index, 2);
          } else {
            removed.push(msgs[index]);
            msgs.splice(index, 1);
          }
          const removedIds = removed.map((m) => m.id).filter(Boolean) as string[];
          msgTombstones.add(removedIds.join(","));
          updateSession(t, (s) => ({ ...s, messages: msgs }));
          syncAndBroadcast(t, "messages");
          toast({
            msg: removed.length > 1 ? "已删除 2 条消息" : "已删除消息",
            actionLabel: "撤销",
            actionCb: () => {
              const cur = get().sessions[t];
              if (!cur) return;
              msgTombstones.delete(removedIds.join(","));
              const restored = cur.messages.slice();
              restored.splice(index, 0, ...removed);
              updateSession(t, (s) => ({ ...s, messages: restored }));
              syncAndBroadcast(t, "messages");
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
          updateSession(t, (s) => ({ ...s, messages: s.messages.slice(0, index) }));
          get().syncThread(t);
          setTimeout(() => get().send(text), 0);
        },

        setModel: (m, label) =>
          set((st) => ({
            settings: { ...st.settings, model: m },
            modelLabel: label ?? (st.modelLabel || m),
          })),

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
          const jobs: { key: number; file: File }[] = [];
          set((st) => {
            const pend = [...st.pendingUploads];
            for (const file of list) {
              const key = nextUploadKey();
              pend.push({ key, name: file.name, size: file.size });
              jobs.push({ key, file });
            }
            return { pendingUploads: pend };
          });
          for (const { key, file } of jobs) {
            const ctrl = new AbortController();
            uploadCtrls.set(key, ctrl);
            try {
              const uploaded = await uploadFile(file, threadId, ctrl.signal);
              uploadCtrls.delete(key);
              set((st) => ({
                pendingUploads: st.pendingUploads.filter((p) => p.key !== key),
                attachments: [...st.attachments, ...uploaded],
              }));
              toast(`已上传 ${uploaded.length} 个文件`);
            } catch (e) {
              uploadCtrls.delete(key);
              set((st) => ({ pendingUploads: st.pendingUploads.filter((p) => p.key !== key) }));
              if (!(e instanceof DOMException && e.name === "AbortError")) {
                const raw = e instanceof Error ? e.message : String(e);
                const friendly =
                  raw.includes("Failed to fetch") || raw.includes("NetworkError")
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
          uploadCtrls.get(key)?.abort();
          uploadCtrls.delete(key);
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
          if (!text && !atts.length) return;
          if (!requireModel()) return;
          if (get().busyThreads.has(t)) {
            toast("当前会话正在生成中");
            return;
          }
          let content: ChatMessage["content"] = text;
          if (atts.length) {
            const parts: ContentPart[] = [{ type: "text", text: text || "请处理我上传的文件" }];
            atts.forEach((f) => parts.push({ type: "attachment", file: f }));
            content = parts;
          }
          updateSession(t, (s) => ({
            ...s,
            messages: [...s.messages, { role: "user", content, id: genMsgId() }],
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
          await doTurn(t, {
            decision,
            note: note.trim() || undefined,
            approvalId: approval.approval_id,
            messageId,
          });
        },

        stop: async () => {
          const t = get().active;
          const ctrl = t ? get().abortControllers[t] : undefined;
          if (ctrl) ctrl.abort();
          try {
            if (t) await stopGeneration(t);
          } catch {
            /* 后端可能因流已断开而报错，忽略 */
          }
          toast("已发送停止信号");
        },

        setFeedback: (index, fb) => {
          const t = get().active;
          if (!t) return;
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
          syncAndBroadcast(t, "feedback");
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
          const regenFrom = msgs[end]?.id;
          updateSession(t, (st) => ({ ...st, messages: st.messages.slice(0, end), ts: Date.now() }));
          ws.broadcast("sessions", { action: "regenerate", id: t });
          await doTurn(t, null, regenFrom ? { regenerateFrom: regenFrom } : undefined);
        },

        syncThread: (id) => {
          syncAndBroadcast(id, "updated");
        },

        hydrate: async () => {
          const generation = bumpHydrateGeneration();
          try {
            const data = await getJson<{ threads?: Record<string, Session>; deleted_ids?: string[] }>("/api/sessions");
            if (!isCurrentHydrateGeneration(generation)) return;
            const meta = readSyncMeta();
            const deleted = new Set(data.deleted_ids ?? []);
            const serverThreads: Record<string, Session> = { ...(data.threads ?? {}) };
            for (const tid of meta.tombstones) {
              delete serverThreads[tid];
              if (deleted.has(tid)) removeTombstone(tid);
              else void deleteOnServer(tid).catch(() => {});
            }
            for (const tid of deleted) {
              delete serverThreads[tid];
              cancelSessionSync(tid);
              clearPending(tid);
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
                merged[tid] = get().sessions[tid];
                toUpload.push(tid);
              } else {
                const localSess = get().sessions[tid];
                const hasContent = Array.isArray(localSess?.messages) && localSess.messages.length > 0;
                if (hasContent || tid === prevActive) {
                  merged[tid] = localSess;
                  toUpload.push(tid);
                }
              }
            }
            for (const tid of Object.keys(merged)) {
              if (get().sessions[tid]?.pinned) merged[tid] = { ...merged[tid], pinned: true };
            }
            const mostRecent =
              Object.keys(merged).sort((a, b) => (merged[b].ts || 0) - (merged[a].ts || 0))[0] ?? null;
            const newActive = prevActive && merged[prevActive] ? prevActive : mostRecent;
            set({ sessions: merged, active: newActive });
            for (const tid of toUpload) {
              if (!syncRequests.has(tid) && !syncRetry.has(tid)) {
                void doSyncThread(tid, merged[tid], "updated");
              }
            }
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

bindSyncStore({
  getSession: (id) => useConsole.getState().sessions[id],
  hydrate: () => useConsole.getState().hydrate(),
  mergeServerThread: (id, thread) => {
    useConsole.setState((st) => {
      const current = st.sessions[id];
      if (!current) return st;
      return {
        sessions: { ...st.sessions, [id]: { ...thread, pinned: current.pinned ?? thread.pinned } },
      };
    });
  },
});

if (typeof window !== "undefined") {
  if (localStorage.getItem(SYNC_META_KEY) === null) {
    writeSyncMeta({ pending: Object.keys(useConsole.getState().sessions), tombstones: [] });
  }
  void useConsole.getState().hydrate();
}

/** 会话列表：按最近活跃倒序 */
export const sessionsSorted = (s: ConsoleState): [string, Session][] =>
  Object.entries(s.sessions).sort((a, b) => b[1].ts - a[1].ts);

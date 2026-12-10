import { delJson, postJson } from "../../lib/api";
import { ws } from "../../lib/ws";
import type { Session } from "../../types";

/* ---------- syncThread 失败重试队列 ----------
   网络抖动/后端重启瞬间 syncThread 失败时，消息只存在 localStorage。
   失败的会话进入重试队列，指数退避（2s/4s/8s）最多重试 3 次；
   网络恢复（onReconnected）时立即冲刷全部待重试项。 */
interface SyncRetryItem {
  session: Session;
  action: string;
  timer: number | null;
}

export interface SessionSaveResult {
  status?: "saved" | "stale" | "deleted";
  thread?: Session;
}

export interface SyncStoreAdapter {
  getSession: (id: string) => Session | undefined;
  hydrate: () => Promise<void>;
  mergeServerThread: (id: string, thread: Session) => void;
}

export const SYNC_META_KEY = "synapse_console_sync_v1";
const TOMB_CAP = 500;
const SYNC_MAX_RETRY = 3;
const SYNC_BASE_DELAY = 2000;

export const syncRetry = new Map<string, SyncRetryItem>();
export const syncRequests = new Map<string, symbol>();
const sessionDeletes = new Map<string, Promise<{ restore_token?: string }>>();
let _hydrateGeneration = 0;

/** 消息级墓碑：deleteMessage 删除的消息 id 集合（undo 时清除），避免 undo 后再次 sync 又被删 */
export const msgTombstones = new Set<string>();

let _adapter: SyncStoreAdapter | null = null;
export function bindSyncStore(adapter: SyncStoreAdapter) {
  _adapter = adapter;
}

export function bumpHydrateGeneration(): number {
  _hydrateGeneration += 1;
  return _hydrateGeneration;
}

export function isCurrentHydrateGeneration(gen: number): boolean {
  return gen === _hydrateGeneration;
}

export interface SyncMeta {
  pending: string[];
  tombstones: string[];
}

export function readSyncMeta(): SyncMeta {
  try {
    const raw = localStorage.getItem(SYNC_META_KEY);
    if (raw) {
      const m = JSON.parse(raw);
      return {
        pending: Array.isArray(m?.pending) ? m.pending : [],
        tombstones: Array.isArray(m?.tombstones) ? m.tombstones : [],
      };
    }
  } catch {
    /* 损坏按空处理，下次写入自愈 */
  }
  return { pending: [], tombstones: [] };
}

export function writeSyncMeta(m: SyncMeta) {
  try {
    localStorage.setItem(SYNC_META_KEY, JSON.stringify(m));
  } catch {
    /* 配额满：重试队列仍在内存兜底 */
  }
}

export function markPending(id: string) {
  const m = readSyncMeta();
  if (!m.pending.includes(id)) {
    m.pending.push(id);
    writeSyncMeta(m);
  }
}

export function clearPending(id: string) {
  const m = readSyncMeta();
  if (m.pending.includes(id)) {
    m.pending = m.pending.filter((x) => x !== id);
    writeSyncMeta(m);
  }
}

export function addTombstone(id: string) {
  cancelSessionSync(id);
  const m = readSyncMeta();
  m.pending = m.pending.filter((x) => x !== id);
  m.tombstones = [id, ...m.tombstones.filter((x) => x !== id)].slice(0, TOMB_CAP);
  writeSyncMeta(m);
}

export function removeTombstone(id: string) {
  const m = readSyncMeta();
  m.tombstones = m.tombstones.filter((x) => x !== id);
  writeSyncMeta(m);
}

export function cancelSessionSync(id: string) {
  const retry = syncRetry.get(id);
  if (retry?.timer != null) clearTimeout(retry.timer);
  syncRetry.delete(id);
  syncRequests.delete(id);
}

function scheduleSyncRetry(id: string, session: Session, action: string, attempt: number) {
  const retry: SyncRetryItem = { session, action, timer: null };
  if (attempt <= SYNC_MAX_RETRY) {
    retry.timer = window.setTimeout(() => {
      if (syncRetry.get(id) === retry) void doSyncThread(id, session, action, attempt);
    }, SYNC_BASE_DELAY * Math.pow(2, attempt - 1));
  }
  syncRetry.set(id, retry);
}

export function flushSyncRetry() {
  for (const [id, item] of Array.from(syncRetry)) {
    void doSyncThread(id, item.session, item.action);
  }
}

export function deleteOnServer(id: string) {
  const existing = sessionDeletes.get(id);
  if (existing) return existing;
  const request = delJson<{ restore_token?: string }>(`/api/sessions/${encodeURIComponent(id)}`)
    .then((result) => {
      bumpHydrateGeneration();
      removeTombstone(id);
      return result;
    })
    .finally(() => sessionDeletes.delete(id));
  sessionDeletes.set(id, request);
  return request;
}

export async function doSyncThread(id: string, s: Session, action: string, attempt = 0) {
  cancelSessionSync(id);
  if (!_adapter?.getSession(id) || readSyncMeta().tombstones.includes(id)) return;
  const request = Symbol(id);
  syncRequests.set(id, request);
  markPending(id);
  try {
    const result = await postJson<SessionSaveResult>("/api/sessions", {
      id,
      title: s.title,
      ts: s.ts,
      messages: s.messages,
    });
    if (syncRequests.get(id) !== request) return;
    clearPending(id);
    if (result.status === "deleted") {
      void _adapter.hydrate();
      return;
    }
    if (result.status === "stale" && result.thread) {
      _adapter.mergeServerThread(id, result.thread);
    }
    ws.broadcast("sessions", { action, id });
  } catch {
    if (syncRequests.get(id) !== request) return;
    scheduleSyncRetry(id, s, action, attempt + 1);
  } finally {
    if (syncRequests.get(id) === request) syncRequests.delete(id);
  }
}

export function syncAndBroadcast(id: string, action: string) {
  const s = _adapter?.getSession(id);
  if (!s) return;
  void doSyncThread(id, s, action);
}

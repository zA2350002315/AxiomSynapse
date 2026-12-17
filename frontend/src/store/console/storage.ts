import type { PersistStorage } from "zustand/middleware";
import type { ModelsConfig, PersistedState } from "../../types";

export const STORE_KEY = "synapse_console_v2";
/** 前端不再硬编码默认模型：空 = 请求不带 model 字段，由后端按 models.json 的
 *  default_model 解析（后端唯一真源）。启动时 syncDefaultModel 会再把配置值写进来。 */
export const DEFAULT_MODEL = "";

/** 把模型 id 解析为可读显示名（label → model → id），全 UI 统一口径，避免各组件显示不一致 */
export function resolveModelLabel(cfg: ModelsConfig | null, id: string): string {
  if (!id) return "未配置模型";
  const m = cfg?.models?.find((x) => x.id === id);
  return m?.label || m?.model || id;
}

let _uploadKey = 0;
export const uploadCtrls = new Map<number, AbortController>();
export function nextUploadKey(): number {
  return ++_uploadKey;
}

/** 消息稳定 id：时间戳 + 随机数，用于 React key（避免 index 复用导致 DOM 错位） */
let _msgIdSeq = 0;
export function genMsgId(): string {
  _msgIdSeq += 1;
  return "m" + Date.now().toString(36) + _msgIdSeq.toString(36);
}

/** persist 写盘防抖 + 空闲调度：流式输出时避免每 300ms 同步 JSON.stringify
 *  阻塞 60fps 渲染帧；合并写入至 800ms 后在 requestIdleCallback 空闲期落盘，页面卸载前同步 flush。 */
let _lsWriteTimer: number | null = null;
let _lsIdleId: number | null = null;
let _lsPendingWrite: { name: string; value: PersistedState } | null = null;

function _flushLsWrite() {
  if (_lsWriteTimer !== null) {
    clearTimeout(_lsWriteTimer);
    _lsWriteTimer = null;
  }
  if (_lsIdleId !== null && typeof cancelIdleCallback === "function") {
    cancelIdleCallback(_lsIdleId);
    _lsIdleId = null;
  }
  if (!_lsPendingWrite) return;
  try {
    localStorage.setItem(_lsPendingWrite.name, JSON.stringify(_lsPendingWrite.value));
  } catch {
  }
  _lsPendingWrite = null;
}

if (typeof window !== "undefined") {
  window.addEventListener("beforeunload", _flushLsWrite);
  window.addEventListener("pagehide", _flushLsWrite);
}

/** 自定义存储：只写 {sessions, active, settings} 裸对象，与旧版格式二进制兼容 */
export const legacyStorage: PersistStorage<PersistedState> = {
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
    _lsPendingWrite = { name, value: value.state as PersistedState };
    if (_lsWriteTimer !== null) return;
    _lsWriteTimer = window.setTimeout(() => {
      _lsWriteTimer = null;
      if (typeof requestIdleCallback === "function") {
        _lsIdleId = requestIdleCallback(() => {
          _lsIdleId = null;
          _flushLsWrite();
        }, { timeout: 1500 });
      } else {
        _flushLsWrite();
      }
    }, 800);
  },
  removeItem: (name) => {
    _flushLsWrite();
    localStorage.removeItem(name);
  },
};

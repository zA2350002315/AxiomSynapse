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

/* 上传中占位：key 自增 + AbortController 映射（模块级，不进 store，避免 persist 序列化） */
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

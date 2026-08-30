/* ================= UI 全局状态：toast / 自定义确认 / 弹层 / 灯箱 / 错误条 =================
   注：控制台常跑在沙箱 iframe 里，浏览器原生 confirm/alert 被禁，必须自实现确认框。 */

import { create } from "zustand";

export type SettingsTab =
  | "groups"
  | "workers"
  | "image"
  | "model"
  | "automations"
  | "memories"
  | "skills"
  | "rules"
  | "tasks"
  | "a2a"
  | "logs"
  | "general";

interface UiState {
  /* toast */
  toastMsg: string;
  toastSeq: number;
  toast: (msg: string) => void;

  /* 自定义确认框 */
  confirmMsg: string | null;
  confirmCb: (() => void) | null;
  askConfirm: (msg: string, onOk: () => void) => void;
  confirmYes: () => void;
  confirmNo: () => void;

  /* 设置弹窗 */
  settingsOpen: boolean;
  tab: SettingsTab;
  footHint: string;
  openSettings: () => void;
  closeSettings: () => void;
  switchTab: (t: SettingsTab) => void;
  setFootHint: (s: string) => void;

  /* 工作目录选择器 */
  dirPickerOpen: boolean;
  openDirPicker: () => void;
  closeDirPicker: () => void;

  /* 图片灯箱 */
  lightboxSrc: string | null;
  openLightbox: (src: string) => void;
  closeLightbox: () => void;

  /* 运行时错误条（免开 F12 排查） */
  errMsg: string | null;
  showErr: (msg: string) => void;
  clearErr: () => void;

  /* 右栏视图：轨迹 / 运行日志 / 突触图 / 产物 */
  rightView: "trace" | "logs" | "graph" | "artifacts";
  setRightView: (v: "trace" | "logs" | "graph" | "artifacts") => void;

  /* 移动端会话抽屉（≤760px 时侧栏变抽屉，桌面端 CSS 忽略该状态） */
  sbOpen: boolean;
  toggleSb: () => void;
  closeSb: () => void;
}

export const useUi = create<UiState>((set, get) => ({
  toastMsg: "",
  toastSeq: 0,
  // seq 自增：同一条文案连续触发也能重新起 toast 动画
  toast: (msg) => set((s) => ({ toastMsg: msg, toastSeq: s.toastSeq + 1 })),

  confirmMsg: null,
  confirmCb: null,
  askConfirm: (msg, onOk) => set({ confirmMsg: msg, confirmCb: onOk }),
  confirmYes: () => {
    const cb = get().confirmCb;
    set({ confirmMsg: null, confirmCb: null });
    cb?.();
  },
  confirmNo: () => set({ confirmMsg: null, confirmCb: null }),

  settingsOpen: false,
  tab: "groups",
  footHint: "",
  openSettings: () => set({ settingsOpen: true, tab: "groups", footHint: "" }),
  closeSettings: () => set({ settingsOpen: false }),
  switchTab: (t) => set({ tab: t, footHint: "" }),
  setFootHint: (s) => set({ footHint: s }),

  dirPickerOpen: false,
  openDirPicker: () => set({ dirPickerOpen: true }),
  closeDirPicker: () => set({ dirPickerOpen: false }),

  lightboxSrc: null,
  openLightbox: (src) => set({ lightboxSrc: src }),
  closeLightbox: () => set({ lightboxSrc: null }),

  errMsg: null,
  showErr: (msg) => set({ errMsg: msg }),
  clearErr: () => set({ errMsg: null }),

  rightView: "trace",
  setRightView: (v) => set({ rightView: v }),

  sbOpen: false,
  toggleSb: () => set((s) => ({ sbOpen: !s.sbOpen })),
  closeSb: () => set({ sbOpen: false }),
}));

/** 非组件环境（store / lib）里直接弹 toast */
export const toast = (msg: string) => useUi.getState().toast(msg);

/** 非组件环境里唤起确认框 */
export const askConfirm = (msg: string, onOk: () => void) =>
  useUi.getState().askConfirm(msg, onOk);

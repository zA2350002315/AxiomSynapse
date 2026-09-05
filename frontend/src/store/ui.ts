/* ================= UI 全局状态：toast / 自定义确认 / 弹层 / 灯箱 / 错误条 =================
   注：控制台常跑在沙箱 iframe 里，浏览器原生 confirm/alert 被禁，必须自实现确认框。 */

import { create } from "zustand";

// 设置域 5 个（2026-09-03 产品化收敛）：原 12 个一级 tab 收编，低频面板走域内二级分段
export type SettingsTab =
  | "model"
  | "ability"
  | "memory"
  | "tasks"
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
  /* 设置二级分段（原本地 state 提升为全局，便于 URL 同步） */
  settingsSub: string;
  setSettingsSub: (s: string) => void;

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

  /* 右栏视图：轨迹 / 运行日志 / 产物 / 程序 / 收件箱 */
  rightView: "trace" | "logs" | "artifacts" | "programs" | "inbox";
  setRightView: (v: "trace" | "logs" | "artifacts" | "programs" | "inbox") => void;

  /* 移动端会话抽屉（≤760px 时侧栏变抽屉，桌面端 CSS 忽略该状态） */
  sbOpen: boolean;
  toggleSb: () => void;
  closeSb: () => void;
}

// ---- URL 状态同步（hash，零依赖）：设置浮层可深链 / 刷新恢复 / 浏览器前进后退 ----
function _settingsHash(open: boolean, tab: SettingsTab, sub: string): string {
  const base = location.pathname + location.search;
  return open ? `${base}#settings/${tab}/${sub}` : base;
}
function _writeSettingsHash() {
  const s = useUi.getState();
  try {
    history.replaceState(null, "", _settingsHash(s.settingsOpen, s.tab, s.settingsSub));
  } catch {
    /* 无 history API 环境静默 */
  }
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
  tab: "model",
  footHint: "",
  settingsSub: "",
  openSettings: () => {
    set({ settingsOpen: true, tab: "model", settingsSub: "", footHint: "" });
    _writeSettingsHash();
  },
  closeSettings: () => {
    set({ settingsOpen: false });
    _writeSettingsHash();
  },
  switchTab: (t) => {
    set({ tab: t, settingsSub: "", footHint: "" });
    _writeSettingsHash();
  },
  setSettingsSub: (s) => {
    set({ settingsSub: s });
    _writeSettingsHash();
  },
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

/** 启动时 / 浏览器前进后退时，从 URL hash 恢复设置浮层状态（#settings/<tab>/<sub>） */
export function syncSettingsFromHash() {
  const m = location.hash.match(/^#settings\/([a-z]+)(?:\/([^/]+))?/i);
  if (m) {
    useUi.setState({
      settingsOpen: true,
      tab: m[1] as SettingsTab,
      settingsSub: m[2] || "",
      footHint: "",
    });
  } else if (useUi.getState().settingsOpen) {
    // 后退到无设置态的 URL：关闭浮层（直接 setState 不写 hash，避免循环）
    useUi.setState({ settingsOpen: false });
  }
}

/* ================= UI 全局状态：toast / 自定义确认 / 弹层 / 灯箱 / 错误条 =================
   注：控制台常跑在沙箱 iframe 里，浏览器原生 confirm/alert 被禁，必须自实现确认框。 */

import { create } from "zustand";

// 设置域 9 个（2026-09-07 产品化重构 v2）：连接器/知识库提升为一级，二级走左侧垂直导航
export type SettingsTab =
  | "model"
  | "connectors"
  | "extensions"
  | "memory"
  | "knowledge"
  | "tasks"
  | "multi-agent"
  | "a2a"
  | "system"
  | "diagnosis";

interface UiState {
  /* toast */
  toastMsg: string | { msg: string; actionLabel?: string; actionCb?: () => void; detail?: string; type?: "info" | "error" };
  toastSeq: number;
  toast: (msg: string | { msg: string; actionLabel?: string; actionCb?: () => void }) => void;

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

  /* 命令面板（Cmd+K） */
  commandPaletteOpen: boolean;
  openCommandPalette: () => void;
  closeCommandPalette: () => void;
  toggleCommandPalette: () => void;

  /* 快捷键帮助面板（Ctrl+/） */
  shortcutsHelpOpen: boolean;
  openShortcutsHelp: () => void;
  closeShortcutsHelp: () => void;
  toggleShortcutsHelp: () => void;

  /* 工作目录选择器 */
  workdir: string;
  dirPickerOpen: boolean;
  openDirPicker: () => void;
  closeDirPicker: () => void;

  /* 图片灯箱 */
  lightboxSrc: string | null;
  openLightbox: (src: string) => void;
  closeLightbox: () => void;

  /* 产物库（独立全屏视图） */
  artifactsOpen: boolean;
  tasksOpen: boolean;
  taskFocusId: string | null;
  taskDraft: import("../lib/taskWorkspace").SteeringDraft | null;
  openTasks: (id?: string,draft?: import("../lib/taskWorkspace").SteeringDraft) => void;
  closeTasks: () => void;
  openArtifacts: () => void;
  closeArtifacts: () => void;

  executionOpen: boolean;
  executionTab: "task-tools" | "task-files" | "task-programs";
  setExecutionOpen: (open: boolean) => void;
  openExecutionTab: (tab: "task-tools" | "task-files" | "task-programs") => void;

  /* 工作流画布（与产物库/设置平级的顶层全屏视图） */
  canvasOpen: boolean;
  openCanvas: () => void;
  closeCanvas: () => void;

  /* 程序编排工作台（独立全屏视图） */
  studioOpen: boolean;
  studioProgramId: string | null;
  studioMode: "program" | "workflow";
  openStudio: (id: string | null) => void;
  openWorkflow: () => void;
  closeStudio: () => void;
  focusMode: boolean;
  toggleFocusMode: () => void;

  /* 多智能体协作（独立全屏视图） */
  collabOpen: boolean;
  openCollab: () => void;
  closeCollab: () => void;

  /* 运行时错误条（免开 F12 排查） */
  errMsg: string | null;
  /** 错误技术详情（堆栈/URL/行列号等），ErrorBar 展开后展示 */
  errDetail: string | null;
  showErr: (msg: string, detail?: string) => void;
  clearErr: () => void;

  /* 右栏视图：轨迹 / 运行日志 / 产物 / 程序 / 收件箱 */
  rightView: "trace" | "artifacts" | "programs" | "inbox";
  setRightView: (v: "trace" | "artifacts" | "programs" | "inbox") => void;
  panelWidth: number;
  setPanelWidth: (w: number) => void;

  /* 底部日志面板 */
  bottomLogOpen: boolean;
  toggleBottomLog: () => void;
  bottomLogHeight: number;
  setBottomLogHeight: (h: number) => void;

  /* 移动端会话抽屉（≤760px 时侧栏变抽屉，桌面端 CSS 忽略该状态） */
  sbOpen: boolean;
  toggleSb: () => void;
  closeSb: () => void;

  /* 输入框预填（空状态快捷指令 chips → 输入框，替代原 CustomEvent 通信） */
  prefillText: string;
  prefillSeq: number;
  setPrefillText: (text: string) => void;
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

  commandPaletteOpen: false,
  openCommandPalette: () => set({ commandPaletteOpen: true }),
  closeCommandPalette: () => set({ commandPaletteOpen: false }),
  toggleCommandPalette: () => set((s) => ({ commandPaletteOpen: !s.commandPaletteOpen })),

  shortcutsHelpOpen: false,
  openShortcutsHelp: () => set({ shortcutsHelpOpen: true }),
  closeShortcutsHelp: () => set({ shortcutsHelpOpen: false }),
  toggleShortcutsHelp: () => set((s) => ({ shortcutsHelpOpen: !s.shortcutsHelpOpen })),

  workdir: "",
  dirPickerOpen: false,
  openDirPicker: () => set({ dirPickerOpen: true }),
  closeDirPicker: () => set({ dirPickerOpen: false }),

  lightboxSrc: null,
  openLightbox: (src) => set({ lightboxSrc: src }),
  closeLightbox: () => set({ lightboxSrc: null }),

  artifactsOpen: false,
  tasksOpen: false,
  taskFocusId: null,
  taskDraft: null,
  openTasks: (id,draft) => set({ tasksOpen: true,taskFocusId:id || null,taskDraft:draft || null }),
  closeTasks: () => set({ tasksOpen: false,taskFocusId:null,taskDraft:null }),
  openArtifacts: () => set({ artifactsOpen: true }),
  closeArtifacts: () => set({ artifactsOpen: false }),
  executionOpen: false,
  executionTab: "task-tools",
  setExecutionOpen: (open) => set({ executionOpen: open }),
  openExecutionTab: (tab) => set({ executionOpen: true, executionTab: tab }),
  canvasOpen: false,
  openCanvas: () => set({ canvasOpen: true }),
  closeCanvas: () => set({ canvasOpen: false }),
  studioOpen: false,
  studioProgramId: null,
  studioMode: "program",
  openStudio: (id) => set({ studioOpen: true, studioProgramId: id, studioMode: "program" }),
  openWorkflow: () => set({ studioOpen: true, studioProgramId: null, studioMode: "workflow" }),
  closeStudio: () => set({ studioOpen: false, studioProgramId: null, studioMode: "program" }),
  focusMode: false,
  toggleFocusMode: () => set((s) => { const v = !s.focusMode; document.body.classList.toggle("focus-mode", v); return { focusMode: v }; }),

  collabOpen: false,
  openCollab: () => set({ collabOpen: true }),
  closeCollab: () => set({ collabOpen: false }),

  errMsg: null,
  errDetail: null,
  showErr: (msg, detail) => set({ errMsg: msg, errDetail: detail ?? null }),
  clearErr: () => set({ errMsg: null, errDetail: null }),

  rightView: (localStorage.getItem("axiom_rightView") as "trace" | "programs" | "inbox") || "trace",
  setRightView: (v) => {
    localStorage.setItem("axiom_rightView", v);
    set({ rightView: v });
    if (v === "artifacts") {
      set({ artifactsOpen: true });
    } else if (v === "trace") {
      set({ executionOpen: true, executionTab: "task-tools" });
    } else if (v === "programs") {
      set({ executionOpen: true, executionTab: "task-programs" });
    } else if (v === "inbox") {
      set({ settingsOpen: true, tab: "a2a", settingsSub: "a2a", footHint: "" });
      _writeSettingsHash();
    }
  },
  panelWidth: parseInt(localStorage.getItem("axiom_panelWidth") || "340", 10),
  setPanelWidth: (w) => { localStorage.setItem("axiom_panelWidth", String(w)); set({ panelWidth: w }); },

  bottomLogOpen: false,
  toggleBottomLog: () => {
    const s = get();
    if (s.settingsOpen && s.tab === "diagnosis") {
      s.closeSettings();
    } else {
      set({ settingsOpen: true, tab: "diagnosis", settingsSub: "logs", footHint: "" });
      _writeSettingsHash();
    }
  },
  bottomLogHeight: parseInt(localStorage.getItem("axiom_bottomLogHeight") || "220", 10),
  setBottomLogHeight: (h) => { localStorage.setItem("axiom_bottomLogHeight", String(h)); set({ bottomLogHeight: h }); },

  sbOpen: false,
  // 桌面端：body.sb-hidden 隐藏侧栏（CSS grid 列宽归 0）；移动端：抽屉开关。
  // 同一状态同时驱动两者（移动端媒体查询不生效，互不干扰）。
  toggleSb: () => set((s) => {
    const open = !s.sbOpen;
    document.body.classList.toggle("sb-hidden", open);
    return { sbOpen: open };
  }),
  closeSb: () => {
    document.body.classList.remove("sb-hidden");
    set({ sbOpen: false });
  },

  prefillText: "",
  prefillSeq: 0,
  setPrefillText: (text) => set((s) => ({ prefillText: text, prefillSeq: s.prefillSeq + 1 })),
}));

/** 非组件环境（store / lib）里直接弹 toast */
export const toast = (msg: string | { msg: string; actionLabel?: string; actionCb?: () => void }) => useUi.getState().toast(msg);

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

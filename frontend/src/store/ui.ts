
import { create } from "zustand";

export type SettingsTab = "model" | "connectors" | "memory" | "system";

interface UiState {
  toastMsg: string | { msg: string; actionLabel?: string; actionCb?: () => void; detail?: string; type?: "info" | "error" };
  toastSeq: number;
  toast: (msg: string | { msg: string; actionLabel?: string; actionCb?: () => void }) => void;

  confirmMsg: string | null;
  confirmCb: (() => void) | null;
  askConfirm: (msg: string, onOk: () => void) => void;
  confirmYes: () => void;
  confirmNo: () => void;

  settingsOpen: boolean;
  tab: SettingsTab;
  footHint: string;
  openSettings: () => void;
  closeSettings: () => void;
  switchTab: (t: SettingsTab) => void;
  setFootHint: (s: string) => void;
  settingsSub: string;
  setSettingsSub: (s: string) => void;

  commandPaletteOpen: boolean;
  openCommandPalette: () => void;
  closeCommandPalette: () => void;
  toggleCommandPalette: () => void;

  shortcutsHelpOpen: boolean;
  openShortcutsHelp: () => void;
  closeShortcutsHelp: () => void;
  toggleShortcutsHelp: () => void;

  workdir: string;
  dirPickerOpen: boolean;
  openDirPicker: () => void;
  closeDirPicker: () => void;

  lightboxSrc: string | null;
  openLightbox: (src: string) => void;
  closeLightbox: () => void;

  artifactsOpen: boolean;
  openArtifacts: () => void;
  closeArtifacts: () => void;

  programsOpen: boolean;
  openPrograms: () => void;
  closePrograms: () => void;

  executionOpen: boolean;
  executionTab: "task-tools" | "task-files" | "task-programs";
  setExecutionOpen: (open: boolean) => void;
  openExecutionTab: (tab: "task-tools" | "task-files" | "task-programs") => void;

  focusMode: boolean;
  toggleFocusMode: () => void;

  errMsg: string | null;
  /** 错误技术详情（堆栈/URL/行列号等），ErrorBar 展开后展示 */
  errDetail: string | null;
  showErr: (msg: string, detail?: string) => void;
  clearErr: () => void;

  rightView: "trace" | "artifacts" | "programs";
  setRightView: (v: "trace" | "artifacts" | "programs") => void;
  toggleBottomLog: () => void;

  sbOpen: boolean;
  toggleSb: () => void;
  closeSb: () => void;

  prefillText: string;
  prefillSeq: number;
  setPrefillText: (text: string) => void;
}

function _settingsHash(open: boolean, tab: SettingsTab, sub: string): string {
  const base = location.pathname + location.search;
  return open ? `${base}#settings/${tab}/${sub}` : base;
}
function _writeSettingsHash() {
  const s = useUi.getState();
  try {
    history.replaceState(null, "", _settingsHash(s.settingsOpen, s.tab, s.settingsSub));
  } catch {
  }
}

export const useUi = create<UiState>((set, get) => ({
  toastMsg: "",
  toastSeq: 0,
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
  openArtifacts: () => set({ artifactsOpen: true }),
  closeArtifacts: () => set({ artifactsOpen: false }),
  programsOpen: false,
  openPrograms: () => set({ programsOpen: true }),
  closePrograms: () => set({ programsOpen: false }),
  executionOpen: false,
  executionTab: "task-tools",
  setExecutionOpen: (open) => set({ executionOpen: open }),
  openExecutionTab: (tab) => set({ executionOpen: true, executionTab: tab }),
  focusMode: false,
  toggleFocusMode: () => set((s) => { const v = !s.focusMode; document.body.classList.toggle("focus-mode", v); return { focusMode: v }; }),

  errMsg: null,
  errDetail: null,
  showErr: (msg, detail) => set({ errMsg: msg, errDetail: detail ?? null }),
  clearErr: () => set({ errMsg: null, errDetail: null }),

  rightView: "trace",
  setRightView: (v) => {
    set({ rightView: v });
    if (v === "artifacts") {
      set({ artifactsOpen: true });
    } else if (v === "trace") {
      set({ executionOpen: true, executionTab: "task-tools" });
    } else if (v === "programs") {
      set({ executionOpen: true, executionTab: "task-programs" });
    }
  },
  toggleBottomLog: () => {
    const s = get();
    if (s.settingsOpen && s.tab === "system" && s.settingsSub === "logs") {
      s.closeSettings();
    } else {
      set({ settingsOpen: true, tab: "system", settingsSub: "logs", footHint: "" });
      _writeSettingsHash();
    }
  },

  sbOpen: false,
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
    const rawTab = m[1].toLowerCase();
    const valid: Record<string, SettingsTab> = {
      model: "model", connectors: "connectors", memory: "memory", system: "system",
      diagnosis: "system",
    };
    const tab = valid[rawTab] ?? "model";
    const sub = rawTab === "diagnosis" ? "logs" : (m[2] || "");
    useUi.setState({ settingsOpen: true, tab, settingsSub: sub, footHint: "" });
  } else if (useUi.getState().settingsOpen) {
    useUi.setState({ settingsOpen: false });
  }
}

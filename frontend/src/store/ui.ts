
import { create } from "zustand";

export type SettingsTab = "model" | "connectors" | "memory" | "system";

export type DockTabKind = "launcher" | "file" | "terminal" | "browser" | "side-qa" | "programs" | "app-preview";

export interface DockTab {
  id: string;
  kind: DockTabKind;
  title: string;
  payload?: string;
  reloadSeq?: number;
}

function _makeDockTab(kind: DockTabKind = "launcher", payload?: string, titleOverride?: string): DockTab {
  const titles: Record<DockTabKind, string> = {
    launcher: "新标签",
    file: payload ? (payload.split(/[\\/]/).pop() || "文件") : "打开文件",
    terminal: "终端",
    browser: "网页预览",
    "side-qa": "侧边追问",
    programs: "程序库",
    "app-preview": "应用预览",
  };
  return {
    id: `dock-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    kind,
    title: titleOverride || titles[kind],
    payload,
    reloadSeq: 1,
  };
}

function _savedDockOpen(): boolean {
  try {
    const saved = localStorage.getItem("synapse_dock_open");
    if (saved === "0") return false;
    if (saved === "1") return true;
  } catch { /* ignore */ }
  return typeof window !== "undefined" && window.innerWidth >= 1080;
}

function _persistDockOpen(v: boolean) {
  try { localStorage.setItem("synapse_dock_open", v ? "1" : "0"); } catch { /* ignore */ }
}

function _savedDockWidth(): number {
  try {
    const v = Number(localStorage.getItem("synapse_dock_width"));
    if (Number.isFinite(v) && v >= 320 && v <= 860) return v;
  } catch { /* ignore */ }
  return 480;
}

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

  dockOpen: boolean;
  dockWidth: number;
  openDock: (kind?: DockTabKind, payload?: string) => void;
  closeDock: () => void;
  toggleDock: () => void;
  setDockWidth: (w: number) => void;
  dockTabs: DockTab[];
  activeDockTabId: string;
  addDockTab: (kind?: DockTabKind, payload?: string) => void;
  openOrFocusDockTab: (kind: DockTabKind, payload?: string, title?: string) => void;
  closeDockTab: (id: string) => void;
  selectDockTab: (id: string) => void;
  updateDockTab: (id: string, patch: Partial<DockTab>) => void;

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

  dockOpen: _savedDockOpen(),
  dockWidth: _savedDockWidth(),
  dockTabs: [{ id: "dock-home", kind: "launcher", title: "新标签" }],
  activeDockTabId: "dock-home",
  openDock: (kind, payload) => set((s) => {
    _persistDockOpen(true);
    if (!kind) return { dockOpen: true };
    const tab = _makeDockTab(kind, payload);
    return {
      dockOpen: true,
      dockTabs: [...s.dockTabs, tab],
      activeDockTabId: tab.id,
    };
  }),
  closeDock: () => { _persistDockOpen(false); set({ dockOpen: false }); },
  toggleDock: () => set((s) => { const next = !s.dockOpen; _persistDockOpen(next); return { dockOpen: next }; }),
  setDockWidth: (w) => {
    const clamped = Math.max(320, Math.min(860, Math.round(w)));
    try { localStorage.setItem("synapse_dock_width", String(clamped)); } catch { /* ignore */ }
    set({ dockWidth: clamped });
  },
  addDockTab: (kind = "launcher", payload) => set((s) => {
    _persistDockOpen(true);
    const tab = _makeDockTab(kind, payload);
    return { dockOpen: true, dockTabs: [...s.dockTabs, tab], activeDockTabId: tab.id };
  }),
  openOrFocusDockTab: (kind, payload, title) => set((s) => {
    // Only auto-open on desktop widths so narrow viewports aren't covered
    const shouldOpen = s.dockOpen || (typeof window !== "undefined" && window.innerWidth >= 1080);
    if (!shouldOpen) return s;
    const existing = s.dockTabs.find((t) =>
      t.kind === kind && (kind === "app-preview" || kind === "programs" || t.payload === payload),
    );
    if (existing) {
      return {
        dockOpen: true,
        activeDockTabId: existing.id,
        dockTabs: s.dockTabs.map((t) =>
          t.id === existing.id
            ? { ...t, payload: payload ?? t.payload, title: title || t.title, reloadSeq: (t.reloadSeq || 0) + 1 }
            : t,
        ),
      };
    }
    const newTab = _makeDockTab(kind, payload, title);
    const active = s.dockTabs.find((t) => t.id === s.activeDockTabId);
    if (active && active.kind === "launcher" && s.dockTabs.length === 1) {
      return { dockOpen: true, dockTabs: [newTab], activeDockTabId: newTab.id };
    }
    const trimmed = s.dockTabs.length >= 8 ? s.dockTabs.slice(1) : s.dockTabs;
    return { dockOpen: true, dockTabs: [...trimmed, newTab], activeDockTabId: newTab.id };
  }),
  closeDockTab: (id) => set((s) => {
    const remaining = s.dockTabs.filter((t) => t.id !== id);
    if (remaining.length === 0) {
      const fresh = _makeDockTab("launcher");
      _persistDockOpen(false);
      return { dockTabs: [fresh], activeDockTabId: fresh.id, dockOpen: false };
    }
    const nextActive = s.activeDockTabId === id ? remaining[remaining.length - 1].id : s.activeDockTabId;
    return { dockTabs: remaining, activeDockTabId: nextActive };
  }),
  selectDockTab: (id) => set({ activeDockTabId: id }),
  updateDockTab: (id, patch) => set((s) => ({
    dockTabs: s.dockTabs.map((t) => (t.id === id ? { ...t, ...patch } : t)),
  })),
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

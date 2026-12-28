
import { create } from "zustand";

export type SettingsTab = "model" | "connectors" | "memory" | "system";

export type DockTabKind = "launcher" | "review" | "file" | "terminal" | "browser" | "side-qa" | "fork-lab" | "plugins" | "app-preview";

export interface DockTab {
  id: string;
  kind: DockTabKind;
  title: string;
  payload?: string;
  reloadSeq?: number;
  width?: number;
}

const MAX_TILED_PANES = 3;

function _defaultPaneWidth(paneCount: number): number {
  return paneCount >= 2 ? 360 : 440;
}

function _makeDockTab(kind: DockTabKind = "launcher", payload?: string, titleOverride?: string, width?: number): DockTab {
  const titles: Record<DockTabKind, string> = {
    launcher: "New Pane",
    review: "Review",
    file: payload ? (payload.split(/[\\/]/).pop() || "File") : "Open File",
    terminal: "Terminal",
    browser: "Browser",
    "side-qa": "Side Question",
    "fork-lab": "Fork Lab",
    plugins: "Plugins",
    "app-preview": "Preview",
  };
  return {
    id: `dock-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    kind,
    title: titleOverride || titles[kind],
    payload,
    reloadSeq: 1,
    width: width ?? 420,
  };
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
  hitlMode: "default" | "full" | "strict";
  setHitlMode: (mode: "default" | "full" | "strict") => void;
  dirPickerOpen: boolean;
  openDirPicker: () => void;
  closeDirPicker: () => void;

  lightboxSrc: string | null;
  openLightbox: (src: string) => void;
  closeLightbox: () => void;

  artifactsOpen: boolean;
  openArtifacts: () => void;
  closeArtifacts: () => void;

  dockOpen: boolean;
  dockWidth: number;
  openDock: (kind?: DockTabKind, payload?: string) => void;
  closeDock: () => void;
  toggleDock: () => void;
  setDockWidth: (w: number) => void;
  dockTabs: DockTab[];
  activeDockTabId: string;
  addDockTab: (kind?: DockTabKind, payload?: string) => void;
  splitDockPane: (afterId?: string, kind?: DockTabKind, payload?: string, width?: number) => void;
  toggleDockPaneKind: (kind: DockTabKind) => void;
  setDockTabWidth: (id: string, width: number) => void;
  openOrFocusDockTab: (kind: DockTabKind, payload?: string, title?: string) => void;
  openFileInDock: (path: string) => void;
  closeDockTab: (id: string) => void;
  selectDockTab: (id: string) => void;
  updateDockTab: (id: string, patch: Partial<DockTab>) => void;

  executionOpen: boolean;
  executionTab: "task-tools" | "task-files";
  setExecutionOpen: (open: boolean) => void;
  openExecutionTab: (tab: "task-tools" | "task-files") => void;

  focusMode: boolean;
  toggleFocusMode: () => void;

  errMsg: string | null;
  /** 错误技术详情（堆栈/URL/行列号等），ErrorBar 展开后展示 */
  errDetail: string | null;
  showErr: (msg: string, detail?: string) => void;
  clearErr: () => void;

  rightView: "trace" | "artifacts";
  setRightView: (v: "trace" | "artifacts") => void;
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
  hitlMode: "default",
  setHitlMode: (mode) => set({ hitlMode: mode }),
  dirPickerOpen: false,
  openDirPicker: () => set({ dirPickerOpen: true }),
  closeDirPicker: () => set({ dirPickerOpen: false }),

  lightboxSrc: null,
  openLightbox: (src) => set({ lightboxSrc: src }),
  closeLightbox: () => set({ lightboxSrc: null }),

  artifactsOpen: false,
  openArtifacts: () => set({ artifactsOpen: true }),
  closeArtifacts: () => set({ artifactsOpen: false }),

  dockOpen: false,
  dockWidth: _savedDockWidth(),
  dockTabs: [],
  activeDockTabId: "",
  openDock: (kind, payload) => set((s) => {
    _persistDockOpen(true);
    if (!kind) {
      return {
        dockOpen: true,
        dockTabs: s.dockTabs.length ? s.dockTabs : [_makeDockTab("launcher", undefined, undefined, 420)],
      };
    }
    const tab = _makeDockTab(kind, payload, undefined, _defaultPaneWidth(s.dockTabs.length + 1));
    const nextTabs = s.dockTabs.length >= MAX_TILED_PANES
      ? [...s.dockTabs.slice(0, MAX_TILED_PANES - 1), tab]
      : [...s.dockTabs, tab];
    return {
      dockOpen: true,
      dockTabs: nextTabs,
      activeDockTabId: tab.id,
    };
  }),
  closeDock: () => { _persistDockOpen(false); set({ dockOpen: false }); },
  toggleDock: () => set((s) => {
    const next = !s.dockOpen;
    _persistDockOpen(next);
    if (next && s.dockTabs.length === 0) {
      const fresh = _makeDockTab("launcher", undefined, undefined, 420);
      return { dockOpen: true, dockTabs: [fresh], activeDockTabId: fresh.id };
    }
    return { dockOpen: next };
  }),
  setDockWidth: (w) => {
    const clamped = Math.max(260, Math.min(860, Math.round(w)));
    try { localStorage.setItem("synapse_dock_width", String(clamped)); } catch { /* ignore */ }
    set({ dockWidth: clamped });
  },
  setDockTabWidth: (id, width) => set((s) => {
    const clamped = Math.max(260, Math.min(820, Math.round(width)));
    return {
      dockTabs: s.dockTabs.map((t) => (t.id === id ? { ...t, width: clamped } : t)),
    };
  }),
  addDockTab: (kind = "launcher", payload) => get().splitDockPane(undefined, kind, payload),
  splitDockPane: (afterId, kind = "launcher", payload, width) => set((s) => {
    _persistDockOpen(true);
    const paneW = width ?? _defaultPaneWidth(s.dockTabs.length + 1);
    const tab = _makeDockTab(kind, payload, undefined, paneW);
    if (!s.dockOpen) {
      return { dockOpen: true, dockTabs: [tab], activeDockTabId: tab.id };
    }
    let nextTabs = [...s.dockTabs];
    if (nextTabs.length >= MAX_TILED_PANES) {
      const launcherIdx = nextTabs.findIndex((t) => t.kind === "launcher");
      if (launcherIdx >= 0) {
        nextTabs[launcherIdx] = tab;
      } else {
        nextTabs = [...nextTabs.slice(1), tab];
      }
    } else if (afterId) {
      const idx = nextTabs.findIndex((t) => t.id === afterId);
      if (idx >= 0) nextTabs.splice(idx + 1, 0, tab);
      else nextTabs.push(tab);
    } else {
      nextTabs.push(tab);
    }
    return { dockOpen: true, dockTabs: nextTabs, activeDockTabId: tab.id };
  }),
  toggleDockPaneKind: (kind) => set((s) => {
    const existing = s.dockOpen ? s.dockTabs.find((t) => t.kind === kind) : undefined;
    if (existing) {
      const remaining = s.dockTabs.filter((t) => t.id !== existing.id);
      if (remaining.length === 0) {
        _persistDockOpen(false);
        return { dockOpen: false, dockTabs: [] };
      }
      return {
        dockTabs: remaining,
        activeDockTabId: s.activeDockTabId === existing.id ? remaining[remaining.length - 1].id : s.activeDockTabId,
      };
    }
    _persistDockOpen(true);
    const tab = _makeDockTab(kind, undefined, undefined, _defaultPaneWidth(s.dockTabs.length + 1));
    const base = s.dockOpen ? s.dockTabs : [];
    const nextTabs = base.length >= MAX_TILED_PANES
      ? [...base.slice(0, MAX_TILED_PANES - 1), tab]
      : [...base, tab];
    return { dockOpen: true, dockTabs: nextTabs, activeDockTabId: tab.id };
  }),
  openOrFocusDockTab: (kind, payload, title) => set((s) => {
    _persistDockOpen(true);
    const existing = s.dockTabs.find((t) =>
      t.kind === kind && (kind === "app-preview" || kind === "fork-lab" || kind === "plugins" || kind === "review" || t.payload === payload),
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
    const base = s.dockOpen ? s.dockTabs : [];
    const newTab = _makeDockTab(kind, payload, title, _defaultPaneWidth(base.length + 1));
    const launcherIdx = base.findIndex((t) => t.kind === "launcher");
    if (launcherIdx >= 0) {
      const next = [...base];
      next[launcherIdx] = newTab;
      return { dockOpen: true, dockTabs: next, activeDockTabId: newTab.id };
    }
    const nextTabs = base.length >= MAX_TILED_PANES ? [...base.slice(1), newTab] : [...base, newTab];
    return { dockOpen: true, dockTabs: nextTabs, activeDockTabId: newTab.id };
  }),
  openFileInDock: (rawPath) => set((s) => {
    const cleaned = rawPath.trim().replace(/^file:\/\/\/?/i, "");
    const normalized = /^\/[A-Za-z]:/.test(cleaned) ? cleaned.slice(1) : cleaned;
    const pathWithoutLine = normalized.replace(/(?:#L\d+(?:-L?\d+)?|:\d+(?::\d+)?)$/i, "");
    const title = pathWithoutLine.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "Open File";
    _persistDockOpen(true);
    const existing = s.dockTabs.find((t) => t.kind === "file");
    if (existing) {
      return {
        dockOpen: true,
        activeDockTabId: existing.id,
        dockTabs: s.dockTabs.map((t) =>
          t.id === existing.id
            ? { ...t, payload: normalized, title, reloadSeq: (t.reloadSeq || 0) + 1 }
            : t,
        ),
      };
    }
    const base = s.dockOpen ? s.dockTabs : [];
    const newTab = _makeDockTab("file", normalized, title, _defaultPaneWidth(base.length + 1));
    const launcherIdx = base.findIndex((t) => t.kind === "launcher");
    if (launcherIdx >= 0) {
      const next = [...base];
      next[launcherIdx] = newTab;
      return { dockOpen: true, dockTabs: next, activeDockTabId: newTab.id };
    }
    const nextTabs = base.length >= MAX_TILED_PANES ? [...base.slice(1), newTab] : [...base, newTab];
    return { dockOpen: true, dockTabs: nextTabs, activeDockTabId: newTab.id };
  }),
  closeDockTab: (id) => set((s) => {
    const remaining = s.dockTabs.filter((t) => t.id !== id);
    if (remaining.length === 0) {
      _persistDockOpen(false);
      return { dockTabs: [], activeDockTabId: "", dockOpen: false };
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

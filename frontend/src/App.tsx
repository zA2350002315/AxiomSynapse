import { useEffect, lazy, Suspense } from "react";
import Sidebar from "./components/Sidebar";
import ChatArea from "./components/ChatArea";
import ExecutionPanel from "./components/chat/ExecutionPanel";
const WorkspaceDock = lazy(() => import("./components/WorkspaceDock"));
const SettingsModal = lazy(() => import("./components/SettingsModal"));
const ArtifactsView = lazy(() => import("./components/ArtifactsView"));
const ProgramsView = lazy(() => import("./components/ProgramsView"));
import StarField from "./components/StarField";
import Toast from "./components/Toast";
import ConfirmDialog from "./components/ConfirmDialog";
import Lightbox from "./components/Lightbox";
import ErrorBar from "./components/ErrorBar";
import UpdatePrompt from "./components/UpdatePrompt";
import Onboarding from "./components/Onboarding";
import ErrorBoundary from "./components/ErrorBoundary";
import DirPicker from "./components/DirPicker";
import { Loading } from "./components/ui";
import { CommandPalette } from "./components/CommandPalette";
import { ShortcutsHelp } from "./components/ShortcutsHelp";

import { useConsole } from "./store/console";
import { fetchTools, pushGroups } from "./lib/api";
import { useTrace } from "./store/trace";
import { useUi, syncSettingsFromHash, toast } from "./store/ui";
import { ws } from "./lib/ws";
import { notify, requestNotifyPermission } from "./lib/notify";
import { useKeyboardShortcuts } from "./hooks/useKeyboardShortcuts";

export default function App() {
  const newSession = useConsole((s) => s.newSession);
  const loadForThread = useTrace((s) => s.loadForThread);

  useKeyboardShortcuts();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'f') {
        e.preventDefault();
        useUi.getState().toggleFocusMode();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  useEffect(() => {
    const { active, sessions } = useConsole.getState();
    void useConsole.getState().syncDefaultModel();
    syncSettingsFromHash();
    if (!active && Object.keys(sessions).length === 0) {
      newSession();
    } else if (active) {
      void loadForThread(active);
    }

    const w = window as unknown as Record<string, unknown>;
    w.openSettings = () => useUi.getState().openSettings();
    w.closeSettings = () => useUi.getState().closeSettings();
    w.switchTab = (t: string) => {
      const ui = useUi.getState();
      if (!ui.settingsOpen) ui.openSettings();
      ui.switchTab(t as Parameters<typeof ui.switchTab>[0]);
    };
    w.confirmYes = () => useUi.getState().confirmYes();
    w.toggleGroup = async (g: string) => {
      const d = await fetchTools();
      const toolsArr = d.tools || [];
      const groups = Array.from(new Set(toolsArr.map((t) => (t as { source?: string }).source as string))).sort();
      const cur = d.active_groups;
      const next = cur === "all"
        ? groups.filter((x: string) => x !== g)
        : cur.includes(g)
          ? cur.filter((x: string) => x !== g)
          : [...cur, g];
      await pushGroups(next);
    };

    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    requestNotifyPermission();
    ws.connect();

    const offHitl = ws.on("hitl", (data: any) => {
      const threadId = data?.thread_id || "";
      const active = useConsole.getState().active;
      const toolName = data?.tool_call?.tool || data?.task || "工具调用";
      if (threadId && threadId !== active) {
        toast(`⏸ 会话 ${threadId.slice(0,8)} 有待审批：${toolName}`);
      }
      notify("approval", `待审批：${toolName}`);
    });

    const offAgent = ws.on("agent", (data: any) => {
      const status = data?.status;
      if (status === "ready") {
        toast(`✓ Agent 引擎就绪（${data?.tools || 0} 个工具）`);
      } else if (status === "failed") {
        toast(`⚠ Agent 启动失败：${(data?.error || "").slice(0, 40)}`);
      }
    });

    const offSessions = ws.on("sessions", () => {
      void useConsole.getState().hydrate();
    });

    return () => {
      offHitl();
      offAgent();
      offSessions();
      ws.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const onHash = () => syncSettingsFromHash();
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const ui = useUi.getState();
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        ui.toggleCommandPalette();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key === ",") {
        e.preventDefault();
        ui.openSettings();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "n") {
        e.preventDefault();
        useConsole.getState().newSession();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "l") {
        e.preventDefault();
        const ta = document.getElementById("msgInput") as HTMLTextAreaElement | null;
        if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
        return;
      }
      if (e.key === "\\" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        ui.splitDockPane(ui.activeDockTabId || undefined, "launcher");
        return;
      }
      if (e.key.toLowerCase() === "j" && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey) {
        e.preventDefault();
        ui.toggleDockPaneKind("terminal");
        return;
      }
      if (e.key.toLowerCase() === "d" && (e.ctrlKey || e.metaKey) && e.shiftKey) {
        e.preventDefault();
        ui.toggleDockPaneKind("review");
        return;
      }
      if (e.key.toLowerCase() === "w" && e.altKey && !e.ctrlKey && !e.metaKey) {
        if (ui.dockOpen && ui.activeDockTabId) {
          e.preventDefault();
          ui.closeDockTab(ui.activeDockTabId);
          return;
        }
      }
      if (e.key === "`" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        ui.toggleBottomLog();
        return;
      }
      if (e.key === "Escape") {
        if (e.defaultPrevented || e.isComposing) return;
        if (ui.confirmMsg) { ui.confirmNo(); e.preventDefault(); return; }
        if (ui.lightboxSrc) { ui.closeLightbox(); e.preventDefault(); return; }
        if (ui.shortcutsHelpOpen) { ui.closeShortcutsHelp(); e.preventDefault(); return; }
        if (ui.dirPickerOpen) { ui.closeDirPicker(); e.preventDefault(); return; }
        if (ui.commandPaletteOpen) { ui.closeCommandPalette(); e.preventDefault(); return; }
        if (ui.settingsOpen) { ui.closeSettings(); e.preventDefault(); return; }
        if (ui.programsOpen) { ui.closePrograms(); e.preventDefault(); return; }
        if (ui.artifactsOpen) { ui.closeArtifacts(); e.preventDefault(); return; }
        if (ui.executionOpen) { ui.setExecutionOpen(false); e.preventDefault(); return; }
        const tag = (e.target as HTMLElement)?.tagName;
        if (tag === "TEXTAREA" || tag === "INPUT") return;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const sync = () =>
      document.documentElement.style.setProperty("--vvh", `${Math.round(vv.height)}px`);
    vv.addEventListener("resize", sync);
    sync();
    return () => vv.removeEventListener("resize", sync);
  }, []);

  useEffect(() => {
    if (window.innerWidth <= 760 && !useTrace.getState().collapsed) {
      useTrace.getState().toggleCollapsed();
    }
  }, []);

  const sbOpen = useUi((s) => s.sbOpen);
  const closeSb = useUi((s) => s.closeSb);
  const executionOpen = useUi((s) => s.executionOpen);

  return (
    <ErrorBoundary>
      <StarField />
      <div id="app">
        <Sidebar />
        {sbOpen && <div className="sb-mask show" onClick={closeSb} />}
        <div className="main-col main-col-split">
          <div className="chat-workspace" data-task-open={executionOpen}>
            <ErrorBoundary name="ChatArea"><ChatArea /></ErrorBoundary>
            <ErrorBoundary name="ExecutionPanel"><ExecutionPanel /></ErrorBoundary>
          </div>
          <ErrorBoundary name="WorkspaceDock">
            <Suspense fallback={null}>
              <WorkspaceDock />
            </Suspense>
          </ErrorBoundary>
        </div>
      </div>
      <ErrorBoundary name="SettingsModal">
        <Suspense fallback={<div style={{ padding: 40, display: "flex", justifyContent: "center" }}><Loading text="加载中…" /></div>}>
          <SettingsModal />
        </Suspense>
      </ErrorBoundary>
      <ErrorBoundary name="ArtifactsView">
        <Suspense fallback={<div style={{ padding: 40, display: "flex", justifyContent: "center" }}><Loading text="加载中…" /></div>}>
          <ArtifactsView />
        </Suspense>
      </ErrorBoundary>
      <ErrorBoundary name="ProgramsView">
        <Suspense fallback={<div style={{ padding: 40, display: "flex", justifyContent: "center" }}><Loading text="加载中…" /></div>}>
          <ProgramsView />
        </Suspense>
      </ErrorBoundary>
      <DirPicker />
      <Toast />
      <ConfirmDialog />
      <Lightbox />
      <ErrorBar />
      <UpdatePrompt />
      <Onboarding />
      <CommandPalette />
      <ShortcutsHelp />
    </ErrorBoundary>
  );
}

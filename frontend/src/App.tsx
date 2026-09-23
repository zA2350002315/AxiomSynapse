import { useEffect, lazy, Suspense } from "react";
import Sidebar from "./components/Sidebar";
import ChatArea from "./components/ChatArea";
// 设置弹窗（含 10 个设置面板，~80KB）懒加载：用户点设置按钮才下载
const SettingsModal = lazy(() => import("./components/SettingsModal"));
const TracePanel = lazy(() => import("./components/TracePanel"));
const ArtifactsView = lazy(() => import("./components/ArtifactsView"));
const CanvasView = lazy(() => import("./components/CanvasView"));
const ProgramStudio = lazy(() => import("./components/program/ProgramStudio"));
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
import { CollabRoom } from "./components/collab-v2";
import BottomLogPanel from "./components/BottomLogPanel";

import "./components/collab-v2/collab-v2.css";
import { useConsole } from "./store/console";
import { fetchInterruptedSessions, fetchTools, pushGroups, recoverSession } from "./lib/api";
import { useTrace } from "./store/trace";
import { useUi, askConfirm, syncSettingsFromHash, toast } from "./store/ui";
import { useCollabStore } from "./store/collab";
import { ws } from "./lib/ws";
import { notify, requestNotifyPermission } from "./lib/notify";
import { useKeyboardShortcuts } from "./hooks/useKeyboardShortcuts";

/* ================= 根组件：三栏布局 + 全局浮层 =================
   首屏逻辑（等价于旧 app.js 的 init）：
   - 若没有任何会话，自动新建一个；
   - 若已有 active 会话，载入其历史轨迹。 */
export default function App() {
  const active = useConsole((s) => s.active);
  const sessions = useConsole((s) => s.sessions);
  const newSession = useConsole((s) => s.newSession);
  const loadForThread = useTrace((s) => s.loadForThread);

  /* 全局快捷键：Ctrl+B 侧栏 / Ctrl+/ 帮助 / Esc 停止生成（P1） */
  useKeyboardShortcuts();

  /* 全局快捷键：Ctrl+Shift+F 切换专注模式 */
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
    // 首屏把聊天实际模型同步为配置里的 default_model（避免仍走硬编码 deepseek）
    void useConsole.getState().syncDefaultModel();
    // 任务5：检查未完成会话（崩溃恢复）
    void (async () => {
      try {
        const r = await fetchInterruptedSessions();
        if (r.total > 0) {
          const sid = r.sessions[0].thread_id;
          askConfirm(
            `检测到 ${r.total} 个未完成会话，是否恢复最近的会话 ${sid.slice(0, 8)}？`,
            async () => {
              await recoverSession(sid);
              toast(`已恢复会话 ${sid.slice(0, 8)}，请发送消息继续`);
              useConsole.getState().switchSession(sid);
            },
          );
        }
      } catch { /* 静默：后端不可达时不阻塞首屏 */ }
    })();
    // 从 URL hash 恢复设置浮层（#settings/<tab>/<sub>）：刷新 / 深链 / 前进后退
    syncSettingsFromHash();
    if (!active && Object.keys(sessions).length === 0) {
      newSession();
    } else if (active) {
      void loadForThread(active);
    }

    // e2e 兼容垫片：tests/e2e_run.js 沿用旧 vanilla 前端的 window.* 驱动契约，
    // React 迁移后在此桥接到 zustand store（仅暴露测试动作，无业务逻辑）。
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

    // 仅首屏执行一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ================= WebSocket 全局事件总线 =================
  useEffect(() => {
    requestNotifyPermission();
    ws.connect();

    // HITL 审批推送：其他标签页 / 后台触发的审批，弹通知 + toast
    const offHitl = ws.on("hitl", (data: any) => {
      const threadId = data?.thread_id || "";
      const active = useConsole.getState().active;
      const toolName = data?.tool_call?.tool || data?.task || "工具调用";
      if (threadId && threadId !== active) {
        toast(`⏸ 会话 ${threadId.slice(0,8)} 有待审批：${toolName}`);
      }
      notify("approval", `待审批：${toolName}`);
    });

    // Agent 引擎状态推送
    const offAgent = ws.on("agent", (data: any) => {
      const status = data?.status;
      if (status === "ready") {
        toast(`✓ Agent 引擎就绪（${data?.tools || 0} 个工具）`);
      } else if (status === "failed") {
        toast(`⚠ Agent 启动失败：${(data?.error || "").slice(0, 40)}`);
      }
    });

    // 多标签页同步：其他标签页改了会话列表，刷新本地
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

  // URL hash 变化（浏览器前进 / 后退）时同步设置浮层状态
  useEffect(() => {
    const onHash = () => syncSettingsFromHash();
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // 全局快捷键：Cmd+K 命令面板 / Ctrl+, 设置 / Esc 关弹窗
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const ui = useUi.getState();
      // Ctrl/Cmd + K → 命令面板
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        ui.toggleCommandPalette();
        return;
      }
      // Ctrl/Cmd + , → 设置
      if ((e.metaKey || e.ctrlKey) && e.key === ",") {
        e.preventDefault();
        ui.openSettings();
        return;
      }
      // Ctrl/Cmd + N → 新会话
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "n") {
        e.preventDefault();
        useConsole.getState().newSession();
        return;
      }
      // Ctrl/Cmd + L → 聚焦消息输入框（与 Ctrl+N 区分语义，避免重复绑定新建会话）
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "l") {
        e.preventDefault();
        const ta = document.getElementById("msgInput") as HTMLTextAreaElement | null;
        if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
        return;
      }
      // Ctrl+` → 切换底部日志面板
      if (e.key === "`" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        ui.toggleBottomLog();
        return;
      }
      // Esc → 按浮层优先级从顶层向下关闭最上层一个；输入框内的 Esc 由组件自行处理
      if (e.key === "Escape") {
        const tag = (e.target as HTMLElement)?.tagName;
        if (tag === "TEXTAREA" || tag === "INPUT") return;
        if (ui.lightboxSrc) { ui.closeLightbox(); e.preventDefault(); return; }
        if (ui.shortcutsHelpOpen) { ui.closeShortcutsHelp(); e.preventDefault(); return; }
        if (ui.dirPickerOpen) { ui.closeDirPicker(); e.preventDefault(); return; }
        if (ui.commandPaletteOpen) { ui.closeCommandPalette(); e.preventDefault(); return; }
        if (ui.settingsOpen) { ui.closeSettings(); e.preventDefault(); return; }
        if (ui.artifactsOpen) { ui.closeArtifacts(); e.preventDefault(); return; }
        if (ui.canvasOpen) { ui.closeCanvas(); e.preventDefault(); return; }
        if (ui.studioOpen) { ui.closeStudio(); e.preventDefault(); return; }
        if (ui.collabOpen) { ui.closeCollab(); e.preventDefault(); return; }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // 移动端键盘避让：visualViewport 高度写入 CSS 变量，#app 用它当高度，
  // 键盘弹起时应用自动收缩、输入区保持可见（桌面端该值≈窗口高，无副作用）。
  useEffect(() => {
    const vv = window.visualViewport;
    if (!vv) return;
    const sync = () =>
      document.documentElement.style.setProperty("--vvh", `${Math.round(vv.height)}px`);
    vv.addEventListener("resize", sync);
    sync();
    return () => vv.removeEventListener("resize", sync);
  }, []);

  // 小屏默认收起右栏（fixed 浮层在手机上会盖满全屏），点 ▶ 以 bottom sheet 展开
  useEffect(() => {
    if (window.innerWidth <= 760 && !useTrace.getState().collapsed) {
      useTrace.getState().toggleCollapsed();
    }
  }, []);

  const sbOpen = useUi((s) => s.sbOpen);
  const closeSb = useUi((s) => s.closeSb);
  const collabRoomOpen = useCollabStore((s) => s.roomOpen);
  const setCollabRoomOpen = useCollabStore((s) => s.setRoomOpen);

  return (
    <ErrorBoundary>
      <StarField />
      <div id="app">
        <Sidebar />
        {sbOpen && <div className="sb-mask show" onClick={closeSb} />}
        <div className="main-col">
          <ErrorBoundary name="ChatArea"><ChatArea /></ErrorBoundary>
          <ErrorBoundary name="BottomLogPanel"><BottomLogPanel /></ErrorBoundary>
        </div>
        <ErrorBoundary name="TracePanel"><Suspense fallback={null}><TracePanel /></Suspense></ErrorBoundary>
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
      <ErrorBoundary name="CanvasView">
        <Suspense fallback={<div style={{ padding: 40, display: "flex", justifyContent: "center" }}><Loading text="加载中…" /></div>}>
          <CanvasView />
        </Suspense>
      </ErrorBoundary>
      <ErrorBoundary name="ProgramStudio">
        <Suspense fallback={<div style={{ padding: 40, display: "flex", justifyContent: "center" }}><Loading text="加载中…" /></div>}>
          <ProgramStudio />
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


      {/* v2 多智能体协作弹出卡片（常驻挂载，关闭时 CSS 隐藏，保留会话状态） */}
      <div
        className={"collab-v2-overlay" + (collabRoomOpen ? "" : " collab-v2-overlay-hidden")}
        onClick={(e) => { if (e.target === e.currentTarget) setCollabRoomOpen(false); }}
      >
        <div className="collab-v2-popup">
          <CollabRoom onClose={() => setCollabRoomOpen(false)} />
        </div>
      </div>
    </ErrorBoundary>
  );
}

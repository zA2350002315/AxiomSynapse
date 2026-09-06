import { useEffect, lazy, Suspense } from "react";
import Sidebar from "./components/Sidebar";
import ChatArea from "./components/ChatArea";
import TracePanel from "./components/TracePanel";
// 设置弹窗（含 10 个设置面板，~80KB）懒加载：用户点设置按钮才下载
const SettingsModal = lazy(() => import("./components/SettingsModal"));
import StarField from "./components/StarField";
import Toast from "./components/Toast";
import ConfirmDialog from "./components/ConfirmDialog";
import Lightbox from "./components/Lightbox";
import ErrorBar from "./components/ErrorBar";
import ErrorBoundary from "./components/ErrorBoundary";
import DirPicker from "./components/DirPicker";
import { CommandPalette } from "./components/CommandPalette";
import { useConsole } from "./store/console";
import { useTrace } from "./store/trace";
import { useUi, syncSettingsFromHash } from "./store/ui";

/* ================= 根组件：三栏布局 + 全局浮层 =================
   首屏逻辑（等价于旧 app.js 的 init）：
   - 若没有任何会话，自动新建一个；
   - 若已有 active 会话，载入其历史轨迹。 */
export default function App() {
  const active = useConsole((s) => s.active);
  const sessions = useConsole((s) => s.sessions);
  const newSession = useConsole((s) => s.newSession);
  const loadForThread = useTrace((s) => s.loadForThread);

  useEffect(() => {
    // 首屏把聊天实际模型同步为配置里的 default_model（避免仍走硬编码 deepseek）
    void useConsole.getState().syncDefaultModel();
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
      const r = await fetch("/api/tools");
      const raw = await r.json();
      const d = (raw.ok ? raw.data : raw) as { tools?: { source?: string }[]; active_groups: string[] | "all" };
      const toolsArr = d.tools || [];
      const groups = Array.from(new Set(toolsArr.map((t) => t.source as string))).sort();
      const cur = d.active_groups;
      const next = cur === "all"
        ? groups.filter((x: string) => x !== g)
        : cur.includes(g)
          ? cur.filter((x: string) => x !== g)
          : [...cur, g];
      await fetch("/api/groups", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ groups: next }),
      });
    };

    // 仅首屏执行一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // URL hash 变化（浏览器前进 / 后退）时同步设置浮层状态
  useEffect(() => {
    const onHash = () => syncSettingsFromHash();
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // 全局快捷键：Cmd+K / Ctrl+K 唤起命令面板
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        useUi.getState().toggleCommandPalette();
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

  return (
    <ErrorBoundary>
      <StarField />
      <div id="app">
        <Sidebar />
        {sbOpen && <div className="sb-mask show" onClick={closeSb} />}
        <ErrorBoundary name="ChatArea"><ChatArea /></ErrorBoundary>
        <ErrorBoundary name="TracePanel"><TracePanel /></ErrorBoundary>
      </div>
      <Suspense fallback={null}>
        <SettingsModal />
      </Suspense>
      <DirPicker />
      <Toast />
      <ConfirmDialog />
      <Lightbox />
      <ErrorBar />
      <CommandPalette />
    </ErrorBoundary>
  );
}

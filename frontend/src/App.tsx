import { useEffect } from "react";
import Sidebar from "./components/Sidebar";
import ChatArea from "./components/ChatArea";
import TracePanel from "./components/TracePanel";
import SettingsModal from "./components/SettingsModal";
import StarField from "./components/StarField";
import Toast from "./components/Toast";
import ConfirmDialog from "./components/ConfirmDialog";
import Lightbox from "./components/Lightbox";
import ErrorBar from "./components/ErrorBar";
import DirPicker from "./components/DirPicker";
import { useConsole } from "./store/console";
import { useTrace } from "./store/trace";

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
    if (!active && Object.keys(sessions).length === 0) {
      newSession();
    } else if (active) {
      void loadForThread(active);
    }
    // 仅首屏执行一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <>
      <StarField />
      <div id="app">
        <Sidebar />
        <ChatArea />
        <TracePanel />
      </div>
      <SettingsModal />
      <DirPicker />
      <Toast />
      <ConfirmDialog />
      <Lightbox />
      <ErrorBar />
    </>
  );
}

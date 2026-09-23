import { useCallback, useRef, lazy, Suspense } from "react";
import { useUi } from "../store/ui";
import { ChevronDown, Terminal, X } from "../lib/icons";

// RuntimeLogsPane（~20KB）懒加载：底部面板展开时才下载
const RuntimeLogsPane = lazy(() => import("./settings/RuntimeLogsPane"));

/* ================= 底部日志面板（IDE 风格） =================
   可拖拽调高度，默认折叠。复用 RuntimeLogsPane（运行概览/原始日志/审计日志）。 */

export default function BottomLogPanel() {
  const open = useUi((s) => s.bottomLogOpen);
  const toggle = useUi((s) => s.toggleBottomLog);
  const height = useUi((s) => s.bottomLogHeight);
  const setHeight = useUi((s) => s.setBottomLogHeight);
  const draggingRef = useRef(false);

  const onResizerMouseDown = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    draggingRef.current = true;
    document.body.classList.add("resizing");
    document.body.style.cursor = "row-resize";
    document.body.style.userSelect = "none";

    const startY = e.clientY;
    const startH = height;

    const onMove = (ev: MouseEvent) => {
      if (!draggingRef.current) return;
      const delta = startY - ev.clientY; // 向上拖=增高
      const clamped = Math.max(120, Math.min(500, startH + delta));
      setHeight(clamped);
    };
    const onUp = () => {
      draggingRef.current = false;
      document.body.classList.remove("resizing");
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }, [height, setHeight]);

  if (!open) return null;

  return (
    <div
      id="bottomLogPanel"
      className="bottom-log-panel"
      style={{ height }}
      aria-label="底部日志面板"
    >
      {/* 顶部拖拽条 */}
      <div className="bottom-log-resizer" onMouseDown={onResizerMouseDown} title="拖拽调整高度">
        <div className="bottom-log-resizer-handle" />
      </div>

      {/* 标题栏 */}
      <div className="bottom-log-header">
        <div className="bottom-log-title">
          <Terminal size={14} />
          <span>运行日志</span>
        </div>
        <div className="bottom-log-actions">
          <button
            className="bottom-log-btn"
            onClick={toggle}
            title="折叠（Ctrl+`）"
          >
            <ChevronDown size={14} />
          </button>
          <button
            className="bottom-log-btn"
            onClick={toggle}
            title="关闭"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      {/* 内容区 */}
      <div className="bottom-log-body">
        <Suspense fallback={<div style={{ padding: 20, textAlign: "center", color: "var(--txt-dim)" }}>加载日志…</div>}>
          <RuntimeLogsPane />
        </Suspense>
      </div>
    </div>
  );
}

import { lazy, Suspense, useRef, useCallback } from "react";
import { useTrace } from "../store/trace";
import { useUi } from "../store/ui";
import { useConsole } from "../store/console";
import FlowPanel from "./FlowPanel";
// 程序面板（~26KB，含 A/B 演示台 + 摊销曲线）懒加载：切到"程序"tab 才下载
const ProgramsPanel = lazy(() => import("./ProgramsPanel"));
import InboxPanel from "./InboxPanel";
import { Tabs, Button } from "./ui";
import { ChevronLeft, ChevronRight } from "../lib/icons";

/* ================= 右侧面板（流程 / 产物 / 程序 / 收件箱） =================
   原"轨迹"标签已替换为"流程"（FlowPanel 实时执行流程图）。
   轨迹列表功能已下线，程序面板的调试功能后续移除。 */

export default function TracePanel() {
  const collapsed = useTrace((s) => s.collapsed);
  const panelWidth = useUi((s) => s.panelWidth);
  const setPanelWidth = useUi((s) => s.setPanelWidth);
  const draggingRef = useRef(false);

  const onResizerMouseDown = useCallback((e: React.MouseEvent) => {
    e.preventDefault();
    draggingRef.current = true;
    document.body.classList.add("resizing");
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: MouseEvent) => {
      if (!draggingRef.current) return;
      const w = window.innerWidth - ev.clientX;
      const clamped = Math.max(260, Math.min(560, w));
      setPanelWidth(clamped);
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
  }, [setPanelWidth]);
  const toggleCollapsed = useTrace((s) => s.toggleCollapsed);
  const rightView = useUi((s) => s.rightView);
  const setRightView = useUi((s) => s.setRightView);

  // 收件箱徽标：跨会话聚合待审批数
  const pendingCount = useConsole((s) =>
    Object.values(s.sessions || {}).reduce(
      (n, sess) => n + (sess.messages || []).filter((m) => m.pending).length, 0));

  return (
    <aside
      id="tracePanel"
      className={"panel" + (collapsed ? " collapsed" : "")}
      aria-label="右侧面板"
      style={collapsed ? undefined : { width: panelWidth, flex: "0 0 " + panelWidth + "px" }}
    >
      {!collapsed && <div className="panel-resizer" onMouseDown={onResizerMouseDown} title="拖拽调整宽度" />}
      <div className="tp-head">
        <Button variant="ghost" size="icon" icon={collapsed ? <ChevronRight /> : <ChevronLeft />} onClick={toggleCollapsed} title={collapsed ? "展开" : "折叠"} />
        <div className="tp-tabs">
          <Tabs
            value={rightView}
            onChange={setRightView}
            variant="pill"
            options={[
              { id: "trace", label: "流程" },
              { id: "programs", label: "程序" },
              { id: "inbox", label: pendingCount > 0 ? `收件箱 ${pendingCount}` : "收件箱" },
            ]}
          />
        </div>
      </div>

      {!collapsed && (rightView === "programs" ? (
        <Suspense fallback={null}>
          <ProgramsPanel />
        </Suspense>
      ) : rightView === "inbox" ? (
        <InboxPanel />
      ) : (
        <FlowPanel />
      ))}
    </aside>
  );
}

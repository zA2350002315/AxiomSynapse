import { useState } from "react";
import { useUi } from "../store/ui";
import { useConsole } from "../store/console";
import FlowPanel from "./FlowPanel";
import InboxPanel from "./InboxPanel";
import { Tabs, Button } from "./ui";
import { ChevronRight, ChevronLeft } from "../lib/icons";

/* ================= 右侧浮动面板（流程 / 收件箱） =================
   默认收起在右侧外面，点击浮动按钮滑出。 */

export default function TracePanel() {
  const [open, setOpen] = useState(false);
  const rightView = useUi((s) => s.rightView);
  const setRightView = useUi((s) => s.setRightView);

  // 收件箱徽标：跨会话聚合待审批数
  const pendingCount = useConsole((s) =>
    Object.values(s.sessions || {}).reduce(
      (n, sess) => n + (sess.messages || []).filter((m) => m.pending).length, 0));

  return (
    <>
      {/* 浮动打开按钮 */}
      <button
        onClick={() => setOpen(true)}
        title="打开面板"
        style={{
          position: "fixed",
          right: "10px",
          top: "50%",
          transform: "translateY(-50%)",
          zIndex: 99,
          opacity: open ? 0 : 1,
          pointerEvents: open ? "none" : "auto",
          transition: "opacity .2s",
          width: "36px",
          height: "36px",
          borderRadius: "8px",
          border: "1px solid var(--line)",
          background: "var(--surface)",
          color: "var(--txt)",
          cursor: "pointer",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <ChevronLeft size={18} />
      </button>

      {/* 右侧浮动面板 */}
      <aside
        id="tracePanel"
        className={"panel" + (open ? " open" : "")}
        aria-label="右侧面板"
      >
        <div className="tp-head">
          <Button variant="ghost" size="icon" icon={<ChevronRight />} onClick={() => setOpen(false)} title="关闭" />
          <div className="tp-tabs">
            <Tabs
              value={rightView}
              onChange={setRightView}
              variant="pill"
              options={[
                { id: "trace", label: "流程" },
                { id: "inbox", label: pendingCount > 0 ? `收件箱 ${pendingCount}` : "收件箱" },
              ]}
            />
          </div>
        </div>

        {rightView === "inbox" ? (
          <InboxPanel />
        ) : (
          <FlowPanel />
        )}
      </aside>
    </>
  );
}

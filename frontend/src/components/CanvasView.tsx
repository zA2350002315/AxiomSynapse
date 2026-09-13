import { useEffect } from "react";
import { useUi } from "../store/ui";
import { X, Network } from "../lib/icons";
import ProgramEditor from "./program/ProgramEditor";

/* ================= 工作流画布（顶层全屏视图） =================
   与「产物库 / 设置」平级，从左侧边栏「画布」入口打开；
   内嵌 Dify 模式编排器（开始/LLM/知识/代码/IF-ELSE/输出）。 */

export default function CanvasView() {
  const open = useUi((s) => s.canvasOpen);
  const close = useUi((s) => s.closeCanvas);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);

  if (!open) return null;

  return (
    <div className="art-view-overlay" style={{ opacity: 1, animation: "none" }}>
      <div className="art-view" style={{ opacity: 1, animation: "none" }}
        onClick={(e) => e.stopPropagation()}>
        <div className="art-view-head">
          <div className="art-view-title">
            <Network size={18} />
            <span>工作流画布</span>
          </div>
          <button className="art-view-close" onClick={close} title="关闭 (Esc)">
            <X size={18} />
          </button>
        </div>
        <div className="art-view-body" style={{ display: "flex", flexDirection: "column" }}>
          <ProgramEditor
            initial={null}
            initialId=""
            mode="workflow"
            onClose={close}
            onSaved={() => undefined}  // 保存登记后保持打开，便于继续编辑
            fill
          />
        </div>
      </div>
    </div>
  );
}

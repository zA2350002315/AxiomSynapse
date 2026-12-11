import { useEffect } from "react";
import { useUi } from "../store/ui";
import ArtifactsPanel from "./ArtifactsPanel";
import { X, Archive } from "../lib/icons";

/* ================= 产物库（独立全屏视图） =================
   从左侧边栏「产物库」入口打开，全屏覆盖三栏布局，
   提供更宽敞的产物管理空间（网格/列表、批量操作、详情抽屉）。 */

export default function ArtifactsView() {
  const open = useUi((s) => s.artifactsOpen);
  const close = useUi((s) => s.closeArtifacts);

  // Esc 关闭
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !useUi.getState().confirmMsg) {
        e.preventDefault();
        e.stopPropagation();
        close();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, close]);

  if (!open) return null;

  return (
    <div className="art-view-overlay" onClick={close}>
      <div className="art-view" onClick={(e) => e.stopPropagation()}>
        <div className="art-view-head">
          <div className="art-view-title">
            <Archive size={18} />
            <span>产物库</span>
          </div>
          <button className="art-view-close" onClick={close} title="关闭 (Esc)">
            <X size={18} />
          </button>
        </div>
        <div className="art-view-body">
          <ArtifactsPanel />
        </div>
      </div>
    </div>
  );
}

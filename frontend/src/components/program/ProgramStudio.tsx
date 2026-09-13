import { useEffect, useState } from "react";
import { useUi } from "../../store/ui";
import { programPost } from "../../lib/api";
import type { ProgramDetail } from "../../types";
import ProgramEditor from "./ProgramEditor";
import { X, Network } from "../../lib/icons";

/* ============== 程序编排工作台（独立全屏视图） ==============
   复用产物库全屏布局：从程序面板「＋新建 / 画布编辑」进入，
   整页画布 + 右侧节点检查器，保存后关闭并回到程序面板。 */

export default function ProgramStudio() {
  const open = useUi((s) => s.studioOpen);
  const targetId = useUi((s) => s.studioProgramId);
  const mode = useUi((s) => s.studioMode);
  const close = useUi((s) => s.closeStudio);
  const [detail, setDetail] = useState<ProgramDetail | null>(null);
  const [loadErr, setLoadErr] = useState("");

  // 载入既有程序（新建时 detail=null）
  useEffect(() => {
    if (!open) return;
    let alive = true;
    setDetail(null); setLoadErr("");
    if (targetId) {
      programPost({ action: "get", program_id: targetId })
        .then((r) => {
          if (!alive) return;
          setDetail({ id: targetId, artifact: (r as { artifact: ProgramDetail["artifact"] }).artifact });
        })
        .catch((e) => { if (alive) setLoadErr(String(e)); });
    }
    return () => { alive = false; };
  }, [open, targetId]);

  // Esc 关闭
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, close]);

  if (!open) return null;

  return (
    <div className="art-view-overlay" style={{ opacity: 1, animation: "none" }}>
      <div className="art-view" style={{ opacity: 1, animation: "none" }} onClick={(e) => e.stopPropagation()}>
        <div className="art-view-head">
          <div className="art-view-title">
            <Network size={18} />
            <span>{mode === "workflow" ? "工作流画布（Dify 模式）" : "程序编排工作台"}{targetId ? ` · ${targetId}` : mode === "workflow" ? "" : " · 新建"}</span>
          </div>
          <button className="art-view-close" onClick={close} title="关闭 (Esc)">
            <X size={18} />
          </button>
        </div>
        <div className="art-view-body" style={{ display: "flex", flexDirection: "column" }}>
          {loadErr && <div style={{ color: "#e24b4a", fontSize: 12 }}>载入失败：{loadErr}</div>}
          <ProgramEditor
            initial={detail}
            initialId={targetId ?? ""}
            mode={mode}
            onClose={close}
            onSaved={() => close()}
            fill
          />
        </div>
      </div>
    </div>
  );
}

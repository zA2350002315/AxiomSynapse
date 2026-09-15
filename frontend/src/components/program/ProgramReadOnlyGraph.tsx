import { useMemo } from "react";
import LogicFlowCanvas from "./LogicFlowCanvas";
import { layoutArtifact } from "./flowModel";
import type { ProgramDetail } from "../../types";

/* ============== 程序只读流程图（通用 FlowCanvas 的只读形态） ============== */

export default function ProgramReadOnlyGraph({ detail }: { detail: ProgramDetail }) {
  const { nodes, edges } = useMemo(() => layoutArtifact(detail.artifact), [detail]);
  return (
    <div style={{ height: 260, border: "1px solid var(--line,#e5d9e0)", borderRadius: 10 }}>
      <LogicFlowCanvas nodes={nodes} edges={edges} readOnly showControls={false} fitView />
    </div>
  );
}

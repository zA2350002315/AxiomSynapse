import { useMemo } from "react";
import ReactFlow, {
  Background, Controls, MiniMap, MarkerType,
  type Edge, type Node,
  type DefaultEdgeOptions,
  type OnConnect, type OnEdgesChange, type OnNodesChange,
} from "reactflow";
import "reactflow/dist/style.css";
import CardNode from "./CardNode";

/* ============== 通用 React Flow 画布（编辑 / 只读复用） ==============
   纯展示与交互壳：节点/边数据与布局由外部传入，统一卡片式节点；
   readOnly 时锁定拖拽/连线/选择，用于流程图只读渲染。 */

interface FlowCanvasProps {
  nodes: Node[];
  edges: Edge[];
  readOnly?: boolean;
  onNodesChange?: OnNodesChange;
  onEdgesChange?: OnEdgesChange;
  onConnect?: OnConnect;
  showControls?: boolean;
  showMinimap?: boolean;
  fitView?: boolean;
  deleteKeyCode?: string[] | null;
}

export default function FlowCanvas({
  nodes, edges, readOnly = false,
  onNodesChange, onEdgesChange, onConnect,
  showControls = true, showMinimap = false,
  fitView = true, deleteKeyCode,
}: FlowCanvasProps) {
  const nodeTypes = useMemo(() => ({ card: CardNode }), []);
  const defaultEdgeOptions: DefaultEdgeOptions = useMemo(() => ({
    type: "bezier",
    animated: false,
    style: { stroke: "#c4bfd4", strokeWidth: 1.8 },
    labelStyle: { fontSize: 11, fill: "#8b8599", fontWeight: 500 },
    labelBgStyle: { fill: "var(--bg-elev, #fff)", fillOpacity: 0.92 },
    labelBgPadding: [5, 3] as [number, number],
    labelBgBorderRadius: 6,
    markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16, color: "#c4bfd4" },
  }), []);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      defaultEdgeOptions={defaultEdgeOptions}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      fitView={fitView}
      deleteKeyCode={deleteKeyCode ?? null}
      nodesDraggable={!readOnly}
      nodesConnectable={!readOnly}
      elementsSelectable={!readOnly}
      panOnDrag
      zoomOnScroll
      proOptions={{ hideAttribution: false }}
    >
      <Background gap={22} size={1.5} color="#e2dfea" />
      {showControls && <Controls />}
      {showMinimap && <MiniMap pannable zoomable
        maskColor="rgba(120,90,110,0.08)" nodeColor="#cbb8c5" />}
    </ReactFlow>
  );
}

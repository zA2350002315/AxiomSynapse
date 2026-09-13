import ReactFlow, {
  Background, Controls, MiniMap,
  type Edge, type Node,
  type OnConnect, type OnEdgesChange, type OnNodesChange,
} from "reactflow";
import "reactflow/dist/style.css";

/* ============== 通用 React Flow 画布（编辑 / 只读复用） ==============
   纯展示与交互壳：节点/边数据与布局由外部传入，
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
  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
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
      <Background />
      {showControls && <Controls />}
      {showMinimap && <MiniMap pannable zoomable />}
    </ReactFlow>
  );
}

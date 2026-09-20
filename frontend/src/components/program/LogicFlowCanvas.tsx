import { useEffect, useRef } from "react";
import LogicFlow from "@logicflow/core";
import { Control, MiniMap } from "@logicflow/extension";
import "@logicflow/core/dist/index.css";
import "@logicflow/extension/dist/index.css";
import type { Edge, Node } from "reactflow";
import { KIND_META, type FlowNodeData, type NodeKind } from "./flowModel";

/* ============== LogicFlow 画布（替代 React Flow，自带专业样式） ==============
   滴滴开源，内置圆角矩形节点、贝塞尔连线、工具栏、小地图、网格、右键菜单；
   对外保持与 FlowCanvas 相同的 props 接口。 */

interface LogicFlowCanvasProps {
  nodes: Node[];
  edges: Edge[];
  readOnly?: boolean;
  onNodesChange?: (changes: any) => void;
  onEdgesChange?: (changes: any) => void;
  onConnect?: (connection: any) => void;
  showControls?: boolean;
  showMinimap?: boolean;
  fitView?: boolean;
  deleteKeyCode?: string[] | null;
}

function nodeSummary(d: FlowNodeData): string {
  switch (d.kind) {
    case "start": return "接收用户输入";
    case "llm_call": return d.prompt ? d.prompt.slice(0, 24) : "单次 LLM 调用";
    case "knowledge": return `Top ${d.top_k ?? 4}`;
    case "code": return "受限 Python 执行";
    case "branch": return `${d.cases?.length ?? 0} 个分支`;
    case "answer": return d.template ? d.template.slice(0, 24) : "输出结果";
    case "tool": return d.tool || "选择工具";
    case "llm": return d.prompt ? d.prompt.slice(0, 24) : "LLM 推理";
    case "verify": return "结果校验";
    case "hitl": return "等待人工审批";
    default: return "";
  }
}

export default function LogicFlowCanvas({
  nodes, edges, readOnly = false,
  onNodesChange, onEdgesChange, onConnect,
  showControls = true, showMinimap = false, fitView = true,
}: LogicFlowCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const lfRef = useRef<LogicFlow | null>(null);
  const skipRender = useRef(false);

  useEffect(() => {
    if (!containerRef.current) return;

    const lf = new LogicFlow({
      container: containerRef.current,
      grid: { size: 20, type: "dot", config: { color: "#e2dfea" } },
      background: { color: "#fafafc" },
      edgeType: "bezier",
      keyboard: { enabled: !readOnly },
      isSilentMode: readOnly,
      animation: true,
      plugins: [
        ...(showControls ? [Control] : []),
        ...(showMinimap ? [MiniMap] : []),
      ],
    });

    lf.setTheme({
      rect: {
        rx: 12, ry: 12,
        fill: "var(--surface, #ffffff)",
        stroke: "#e5e1ea",
        strokeWidth: 1.5,
        fontSize: 12.5,
        fontWeight: 600,
        color: "#1e1b2e",
        width: 200,
        height: 56,
      },
      anchor: {
        r: 4, fill: "#6366f1", stroke: "var(--line, #ffffff)", strokeWidth: 2,
      },
    });

    if (!readOnly) {
      lf.on("node:drag,node:add,node:delete", (_: any) => {
        if (skipRender.current) return;
        const data = lf.getGraphData() as any;
        onNodesChange?.(data.nodes);
      });
      lf.on("edge:add,edge:delete,edge:adjust", (_: any) => {
        if (skipRender.current) return;
        const data = lf.getGraphData() as any;
        onEdgesChange?.(data.edges);
      });
      lf.on("edge:connect", (ev: any) => { const data = ev.data;
        onConnect?.({ source: data.sourceNodeId, target: data.targetNodeId });
      });
    }

    lfRef.current = lf;
    return () => { lf.destroy(); lfRef.current = null; };
  }, [readOnly]);

  useEffect(() => {
    const lf = lfRef.current;
    if (!lf) return;
    skipRender.current = true;

    const graphData = {
      nodes: nodes.map((n) => {
        const d = n.data as FlowNodeData;
        const kind = d.kind as NodeKind;
        const meta = KIND_META[kind];
        const status = d.status;
        const stroke = status === "failed" ? "#ef4444"
          : status === "running" ? "#f59e0b"
          : status === "completed" ? "#10b981" : "#e5e1ea";
        return {
          id: n.id,
          type: "rect",
          x: n.position.x + 100,
          y: n.position.y + 28,
          text: `${meta?.icon || ""} ${meta?.label || kind}\n${nodeSummary(d)}`,
          properties: { kind, status, color: meta?.color },
          style: { stroke },
        };
      }),
      edges: edges.map((e) => ({
        id: e.id,
        type: "bezier",
        sourceNodeId: e.source,
        targetNodeId: e.target,
        text: e.label ? String(e.label) : undefined,
      })),
    };

    lf.render(graphData as any);
    if (fitView) setTimeout(() => lf.fitView(40), 50);
    skipRender.current = false;
  }, [nodes, edges, fitView]);

  return <div ref={containerRef} style={{ width: "100%", height: "100%" }} />;
}

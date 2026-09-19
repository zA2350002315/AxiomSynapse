import { useEffect, useRef, useCallback } from "react";
import { LGraph, LGraphCanvas, LiteGraph } from "@comfyorg/litegraph";
import "@comfyorg/litegraph/style.css";
import "./litegraph-custom.css";
import { KIND_META, type NodeKind } from "./flowModel";
import type { Node, Edge } from "reactflow";

/* ============== LiteGraph 画布组件（替换 React Flow） ==============
   深色科技风，ComfyUI 同款工作流编辑器
   接口和原来的 FlowCanvas 保持兼容 */

interface FlowCanvasProps {
  nodes: Node[];
  edges: Edge[];
  readOnly?: boolean;
  onNodesChange?: (changes: any[]) => void;
  onEdgesChange?: (changes: any[]) => void;
  onConnect?: (connection: any) => void;
  onNodeClick?: (node: Node) => void;
  onDrop?: (position: { x: number; y: number }, nodeKind: NodeKind) => void;
  showControls?: boolean;
  showMinimap?: boolean;
  fitView?: boolean;
  deleteKeyCode?: string[] | null;
}

// 节点类型映射
const NODE_TYPE_MAP: Record<NodeKind, string> = {
  start: "axiom/start",
  llm_call: "axiom/llm",
  knowledge: "axiom/knowledge",
  code: "axiom/code",
  branch: "axiom/branch",
  answer: "axiom/output",
  tool: "axiom/llm",
  llm: "axiom/llm",
  verify: "axiom/llm",
  hitl: "axiom/llm",
};

// 注册节点类型
function registerNodeTypes() {
  if ((LiteGraph as any)._axiomNodesRegistered) return;

  // Start 节点
  class StartNode extends LiteGraph.LGraphNode {
    constructor() {
      super("开始");
      (this as any).kind = "start";
      (this as any).color = "#1f9d61";
      (this as any).bgColor = "rgba(31, 157, 97, 0.2)";
      this.addOutput("输出", "*");
      this.setSize([200, 80]);
    }
  }
  LiteGraph.registerNodeType("axiom/start", StartNode);

  // LLM 节点
  class LLMNode extends LiteGraph.LGraphNode {
    constructor() {
      super("LLM");
      (this as any).kind = "llm_call";
      (this as any).color = "#e07aa0";
      (this as any).bgColor = "rgba(224, 122, 160, 0.15)";
      this.addInput("输入", "*");
      this.addOutput("输出", "*");
      this.addWidget("text", "Prompt", "", "prompt");
      this.setSize([220, 110]);
    }
  }
  LiteGraph.registerNodeType("axiom/llm", LLMNode);

  // 知识检索节点
  class KnowledgeNode extends LiteGraph.LGraphNode {
    constructor() {
      super("知识检索");
      (this as any).kind = "knowledge";
      (this as any).color = "#8b6fd6";
      (this as any).bgColor = "rgba(139, 111, 214, 0.15)";
      this.addInput("输入", "*");
      this.addOutput("输出", "*");
      this.setSize([200, 80]);
    }
  }
  LiteGraph.registerNodeType("axiom/knowledge", KnowledgeNode);

  // 代码节点
  class CodeNode extends LiteGraph.LGraphNode {
    constructor() {
      super("代码");
      (this as any).kind = "code";
      (this as any).color = "#d98a3d";
      (this as any).bgColor = "rgba(217, 138, 61, 0.15)";
      this.addInput("输入", "*");
      this.addOutput("输出", "*");
      this.setSize([200, 80]);
    }
  }
  LiteGraph.registerNodeType("axiom/code", CodeNode);

  // 条件分支节点
  class BranchNode extends LiteGraph.LGraphNode {
    constructor() {
      super("IF/ELSE");
      (this as any).kind = "branch";
      (this as any).color = "#3d9ad9";
      (this as any).bgColor = "rgba(61, 154, 217, 0.15)";
      this.addInput("输入", "*");
      this.addOutput("True", "*");
      this.addOutput("False", "*");
      this.setSize([200, 90]);
    }
  }
  LiteGraph.registerNodeType("axiom/branch", BranchNode);

  // 输出节点
  class OutputNode extends LiteGraph.LGraphNode {
    constructor() {
      super("输出");
      (this as any).kind = "answer";
      (this as any).color = "#1f9d61";
      (this as any).bgColor = "rgba(31, 157, 97, 0.15)";
      this.addInput("输入", "*");
      this.setSize([200, 80]);
    }
  }
  LiteGraph.registerNodeType("axiom/output", OutputNode);

  (LiteGraph as any)._axiomNodesRegistered = true;
}

export default function LiteGraphCanvas({
  nodes, edges, readOnly = false,
  onConnect, onNodeClick, onDrop,
  showMinimap = false,
  fitView = true,
}: FlowCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const graphRef = useRef<LGraph | null>(null);
  const lgraphCanvasRef = useRef<LGraphCanvas | null>(null);
  const minimapRef = useRef<HTMLCanvasElement>(null);

  // 初始化画布
  useEffect(() => {
    if (!canvasRef.current) return;

    // 注册节点类型
    registerNodeTypes();

    // 创建图
    const graph = new LGraph();
    graphRef.current = graph;

    // 创建画布
    const canvasEl = canvasRef.current;
    if (!canvasEl) {
      console.error("Canvas element not found");
      return;
    }
    console.log("Canvas element:", canvasEl, canvasEl.tagName, typeof canvasEl.getBoundingClientRect);
    const lgraphCanvas = new LGraphCanvas(canvasEl, graph);
    lgraphCanvasRef.current = lgraphCanvas;

    // 配置画布
    (lgraphCanvas as any).clear_background = true;
    (lgraphCanvas as any).render_background_grid = true;

    // 深色主题
    // 不要手动设置 canvas 属性，会覆盖内部的 canvas DOM 元素引用！

    // 只读模式
    if (readOnly) {
      (lgraphCanvas as any).allow_dragcanvas = false;
      (lgraphCanvas as any).allow_dragnodes = false;
      (lgraphCanvas as any).allow_interaction = false;
    }

    // 连线事件
    (graph as any).onConnectionChange = (info: any) => {
      if (onConnect && info && info.output) {
        onConnect({
          source: info.output.node?.id?.toString() || "",
          target: info.input?.node?.id?.toString() || "",
          sourceHandle: "0",
          targetHandle: "0",
        });
      }
    };

    // 节点点击事件
    (graph as any).onNodeSelected = (node: any) => {
      if (onNodeClick && node) {
        onNodeClick({
          id: node.id?.toString() || "",
          type: "card",
          position: { x: node.pos[0], y: node.pos[1] },
          data: {
            kind: (node as any).kind || "llm_call",
            label: node.title || "",
          },
        } as Node);
      }
    };

    // 适配大小
    const resizeObserver = new ResizeObserver(() => {
      lgraphCanvas.resize();
      updateMinimap();
    });
    resizeObserver.observe(containerRef.current!);

    // 拖放支持
    const handleDrop = (e: DragEvent) => {
      e.preventDefault();
      const nodeKind = e.dataTransfer?.getData("nodeKind") as NodeKind;
      if (!nodeKind || readOnly) return;

      const rect = canvasRef.current!.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;

      // 转换为画布坐标
      const scale = (lgraphCanvas as any).ds?.scale || 1;
      const offsetX = (lgraphCanvas as any).ds?.offset[0] || 0;
      const offsetY = (lgraphCanvas as any).ds?.offset[1] || 0;

      const graphX = (x - offsetX) / scale;
      const graphY = (y - offsetY) / scale;

      onDrop?.({ x: graphX, y: graphY }, nodeKind);
    };

    const handleDragOver = (e: DragEvent) => {
      e.preventDefault();
      e.dataTransfer!.dropEffect = "copy";
    };

    canvasRef.current?.addEventListener("drop", handleDrop);
    canvasRef.current?.addEventListener("dragover", handleDragOver);

    return () => {
      resizeObserver.disconnect();
      canvasRef.current?.removeEventListener("drop", handleDrop);
      canvasRef.current?.removeEventListener("dragover", handleDragOver);
      try {
        graph.clear();
      } catch (e) {
        console.warn("LiteGraph cleanup clear error:", e);
      }
    };
  }, [readOnly, onConnect, onNodeClick, onDrop]);

  // 小地图渲染
  const updateMinimap = useCallback(() => {
    if (!minimapRef.current || !lgraphCanvasRef.current || !graphRef.current) return;

    const minimap = minimapRef.current;
    const ctx = minimap.getContext("2d");
    if (!ctx) return;

    const width = minimap.width;
    const height = minimap.height;

    // 清空
    ctx.fillStyle = "rgba(15, 20, 25, 0.9)";
    ctx.fillRect(0, 0, width, height);

    const graph = graphRef.current;
    const lgraphCanvas = lgraphCanvasRef.current;

    // 计算所有节点的边界
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    (graph as any).nodes?.forEach((node: any) => {
      minX = Math.min(minX, node.pos[0]);
      minY = Math.min(minY, node.pos[1]);
      maxX = Math.max(maxX, node.pos[0] + node.size[0]);
      maxY = Math.max(maxY, node.pos[1] + node.size[1]);
    });

    if (!isFinite(minX)) return;

    const graphWidth = maxX - minX;
    const graphHeight = maxY - minY;
    const scaleX = (width - 20) / graphWidth;
    const scaleY = (height - 20) / graphHeight;
    const scale = Math.min(scaleX, scaleY, 1);

    // 绘制节点
    (graph as any).nodes?.forEach((node: any) => {
      const x = (node.pos[0] - minX) * scale + 10;
      const y = (node.pos[1] - minY) * scale + 10;
      const w = node.size[0] * scale;
      const h = node.size[1] * scale;

      ctx.fillStyle = (node as any).color || "#888";
      ctx.globalAlpha = 0.7;
      ctx.fillRect(x, y, w, h);
    });
    ctx.globalAlpha = 1;

    // 绘制视口
    const viewScale = (lgraphCanvas as any).ds?.scale || 1;
    const viewW = (canvasRef.current?.width || 800) / viewScale;
    const viewH = (canvasRef.current?.height || 600) / viewScale;
    const viewX = ((lgraphCanvas as any).ds?.offset[0] || 0) / viewScale;
    const viewY = ((lgraphCanvas as any).ds?.offset[1] || 0) / viewScale;

    const rx = (viewX - minX) * scale + 10;
    const ry = (viewY - minY) * scale + 10;
    const rw = viewW * scale;
    const rh = viewH * scale;

    ctx.strokeStyle = "#7c9eff";
    ctx.lineWidth = 1;
    ctx.strokeRect(rx, ry, rw, rh);
  }, []);

  // 数据更新
  useEffect(() => {
    if (!graphRef.current || !lgraphCanvasRef.current) return;

    const graph = graphRef.current;
    const lgraphCanvas = lgraphCanvasRef.current;

    // 清空现有节点（用 try-catch 防止 LiteGraph 内部 cursor 错误）
    try {
      graph.clear();
    } catch (e) {
      console.warn("LiteGraph clear error:", e);
    }

    // 创建节点映射
    const nodeMap = new Map<string, any>();

    // 添加节点
    nodes.forEach((node, index) => {
      const kind = (node.data?.kind || "llm_call") as NodeKind;
      const meta = KIND_META[kind as keyof typeof KIND_META] || { label: "节点", color: "#888" };
      const nodeType = NODE_TYPE_MAP[kind] || "axiom/llm";

      const newNode = LiteGraph.createNode(nodeType);
      if (!newNode) return;

      newNode.id = node.id;
      newNode.title = node.data?.label || meta.label;
      newNode.pos = [node.position?.x || 100 + (index % 3) * 250, node.position?.y || 80 + Math.floor(index / 3) * 150];

      // 状态样式
      const status = node.data?.status;
      if (status === "running") {
        (newNode as any).color = "#7c9eff";
        (newNode as any).bgColor = "rgba(124, 158, 255, 0.2)";
      } else if (status === "failed") {
        (newNode as any).color = "#e24b4a";
        (newNode as any).bgColor = "rgba(226, 75, 74, 0.2)";
      } else if (status === "completed") {
        (newNode as any).color = "#1f9d61";
        (newNode as any).bgColor = "rgba(31, 157, 97, 0.2)";
      }

      graph.add(newNode as any);
      nodeMap.set(node.id, newNode);
    });

    // 添加连线
    edges.forEach((edge) => {
      const sourceNode = nodeMap.get(edge.source);
      const targetNode = nodeMap.get(edge.target);
      if (sourceNode && targetNode) {
        try {
          if (sourceNode.outputs && sourceNode.outputs[0] &&
              targetNode.inputs && targetNode.inputs[0]) {
            sourceNode.connect(0, targetNode, 0);
          }
        } catch (e) {
          console.warn("连线失败:", e);
        }
      }
    });

    // 适配视图
    if (fitView) {
      (lgraphCanvas as any).fitView?.();
    }

    (lgraphCanvas as any).setDirty?.(true, true);
    updateMinimap();
  }, [nodes, edges, fitView, updateMinimap]);

  // 动画循环（更新小地图）
  useEffect(() => {
    if (!showMinimap) return;

    let rafId: number;
    const animate = () => {
      updateMinimap();
      rafId = requestAnimationFrame(animate);
    };
    rafId = requestAnimationFrame(animate);

    return () => {
      cancelAnimationFrame(rafId);
    };
  }, [showMinimap, updateMinimap]);

  return (
    <div
      ref={containerRef}
      className="litegraph-container"
      style={{
        width: "100%",
        height: "100%",
        background: "#0f1419",
        borderRadius: "8px",
        overflow: "hidden",
        position: "relative",
      }}
    >
      <canvas
        ref={canvasRef}
        id="litegraph-canvas"
        style={{
          width: "100%",
          height: "100%",
          display: "block",
        }}
      />

      {/* 小地图 */}
      {showMinimap && (
        <canvas
          ref={minimapRef}
          width={180}
          height={120}
          style={{
            position: "absolute",
            bottom: 12,
            right: 12,
            borderRadius: "8px",
            border: "1px solid rgba(255,255,255,0.1)",
            boxShadow: "0 4px 20px rgba(0,0,0,0.3)",
            pointerEvents: "none",
          }}
        />
      )}
    </div>
  );
}

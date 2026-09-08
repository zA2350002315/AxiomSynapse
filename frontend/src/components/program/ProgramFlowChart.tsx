import { useMemo } from "react";
import type { ProgramDetail } from "../../types";

/* ================= 程序流程图可视化（纯 SVG，零依赖） =================
   - 拓扑分层布局：BFS 从入口节点开始，同层水平排列
   - 节点按 kind 着色：tool=蓝 / llm=粉紫 / verify=绿 / hitl=橙
   - 连线用三次贝塞尔曲线，箭头标记
   - 支持执行状态高亮（running/success/failed）通过 activeNodeId/failedNodeId 传入 */

interface NodePos {
  id: string;
  kind: string;
  tool?: string | null;
  prompt?: string | null;
  x: number;
  y: number;
  layer: number;
}

interface FlowChartProps {
  detail: ProgramDetail;
  activeNodeId?: string | null;
  failedNodeId?: string | null;
  completedNodeIds?: string[];
}

const NODE_W = 150;
const NODE_H = 64;
const LAYER_GAP = 90;
const NODE_GAP = 24;
const PADDING = 20;

const KIND_STYLES: Record<string, { bg: string; border: string; icon: string; label: string }> = {
  tool:   { bg: "rgba(124,158,255,.12)",  border: "#7c9eff", icon: "🔧", label: "工具" },
  llm:    { bg: "rgba(224,122,160,.14)",  border: "#e07aa0", icon: "🧠", label: "推理" },
  verify: { bg: "rgba(31,157,97,.12)",    border: "#1f9d61", icon: "✓",  label: "验证" },
  hitl:   { bg: "rgba(250,173,20,.14)",   border: "#faad14", icon: "👤", label: "审批" },
};

function layoutNodes(detail: ProgramDetail): { nodes: NodePos[]; width: number; height: number } {
  const art = detail.artifact;
  const nodes = art.nodes;
  const edges = art.edges ?? [];

  if (nodes.length === 0) return { nodes: [], width: 100, height: 60 };

  // 构建邻接表
  const adj = new Map<string, string[]>();
  const inDeg = new Map<string, number>();
  nodes.forEach((n) => {
    adj.set(n.id, []);
    inDeg.set(n.id, 0);
  });
  edges.forEach(([from, to]) => {
    if (adj.has(from) && adj.has(to)) {
      adj.get(from)!.push(to);
      inDeg.set(to, (inDeg.get(to) ?? 0) + 1);
    }
  });

  // 找入口节点：入度为 0 的，或第一个 llm/tool，或第一个
  let entryId = nodes.find((n) => (inDeg.get(n.id) ?? 0) === 0)?.id;
  if (!entryId) entryId = nodes.find((n) => n.kind === "llm" || n.kind === "tool")?.id ?? nodes[0].id;

  // BFS 分层
  const layer = new Map<string, number>();
  const queue: string[] = [entryId];
  layer.set(entryId, 0);
  while (queue.length > 0) {
    const cur = queue.shift()!;
    const curLayer = layer.get(cur)!;
    for (const next of adj.get(cur) ?? []) {
      if (!layer.has(next)) {
        layer.set(next, curLayer + 1);
        queue.push(next);
      }
    }
  }
  // 未被 BFS 覆盖的节点（孤立节点）放到最后一层
  let maxLayer = Math.max(...Array.from(layer.values()), 0);
  nodes.forEach((n) => {
    if (!layer.has(n.id)) {
      layer.set(n.id, ++maxLayer);
    }
  });

  // 按层分组
  const layers = new Map<number, string[]>();
  nodes.forEach((n) => {
    const l = layer.get(n.id)!;
    if (!layers.has(l)) layers.set(l, []);
    layers.get(l)!.push(n.id);
  });

  // 计算坐标
  const nodeMap = new Map(nodes.map((n) => [n.id, n]));
  const positions: NodePos[] = [];
  const sortedLayers = Array.from(layers.keys()).sort((a, b) => a - b);
  let maxWidth = 0;

  sortedLayers.forEach((l) => {
    const layerNodes = layers.get(l)!;
    const totalWidth = layerNodes.length * NODE_W + (layerNodes.length - 1) * NODE_GAP;
    maxWidth = Math.max(maxWidth, totalWidth);
    const startX = PADDING + (maxWidth - totalWidth) / 2;
    layerNodes.forEach((id, i) => {
      const n = nodeMap.get(id)!;
      positions.push({
        id: n.id,
        kind: n.kind,
        tool: n.tool,
        prompt: n.prompt,
        x: startX + i * (NODE_W + NODE_GAP),
        y: PADDING + l * (NODE_H + LAYER_GAP),
        layer: l,
      });
    });
  });

  const width = maxWidth + PADDING * 2;
  const height = PADDING * 2 + sortedLayers.length * NODE_H + (sortedLayers.length - 1) * LAYER_GAP;

  return { nodes: positions, width, height };
}

export default function ProgramFlowChart({ detail, activeNodeId, failedNodeId, completedNodeIds }: FlowChartProps) {
  const { nodes: positions, width, height } = useMemo(() => layoutNodes(detail), [detail]);
  const edges = detail.artifact.edges ?? [];
  const posMap = useMemo(() => new Map(positions.map((p) => [p.id, p])), [positions]);
  const completedSet = useMemo(() => new Set(completedNodeIds ?? []), [completedNodeIds]);

  if (positions.length === 0) {
    return <div className="pfc-empty">暂无节点</div>;
  }

  // 生成连线路径（三次贝塞尔）
  const edgePaths = edges
    .map(([from, to], i) => {
      const fromPos = posMap.get(from);
      const toPos = posMap.get(to);
      if (!fromPos || !toPos) return null;
      const x1 = fromPos.x + NODE_W / 2;
      const y1 = fromPos.y + NODE_H;
      const x2 = toPos.x + NODE_W / 2;
      const y2 = toPos.y;
      const midY = (y1 + y2) / 2;
      const d = `M ${x1} ${y1} C ${x1} ${midY}, ${x2} ${midY}, ${x2} ${y2}`;
      const isActive = activeNodeId === to;
      return (
        <path
          key={`edge-${i}`}
          d={d}
          fill="none"
          stroke={isActive ? "var(--pink,#e07aa0)" : "var(--line,#d4c5cd)"}
          strokeWidth={isActive ? 2.5 : 1.5}
          markerEnd="url(#arrow)"
          opacity={isActive ? 1 : 0.6}
        />
      );
    })
    .filter(Boolean);

  return (
    <div className="pfc-wrap">
      <svg
        className="pfc-svg"
        viewBox={`0 0 ${width} ${height}`}
        width="100%"
        style={{ maxHeight: 420 }}
      >
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--txt3,#9c8995)" />
          </marker>
        </defs>

        {/* 连线 */}
        {edgePaths}

        {/* 节点 */}
        {positions.map((p) => {
          const style = KIND_STYLES[p.kind] ?? KIND_STYLES.llm;
          const isActive = activeNodeId === p.id;
          const isFailed = failedNodeId === p.id;
          const isCompleted = completedSet.has(p.id);
          const label = p.kind === "tool" && p.tool ? p.tool : p.kind === "llm" ? "LLM 推理" : style.label;
          const sub = p.kind === "llm" && p.prompt
            ? p.prompt.slice(0, 28) + (p.prompt.length > 28 ? "…" : "")
            : p.kind === "tool" && p.tool
              ? `调用 ${p.tool}`
              : p.id;

          return (
            <g key={p.id} className={"pfc-node" + (isActive ? " running" : "") + (isFailed ? " failed" : "") + (isCompleted ? " completed" : "")}>
              <rect
                x={p.x}
                y={p.y}
                width={NODE_W}
                height={NODE_H}
                rx={12}
                fill={isFailed ? "rgba(226,75,74,.1)" : isActive ? "rgba(224,122,160,.2)" : style.bg}
                stroke={isFailed ? "#e24b4a" : isActive ? "var(--pink,#e07aa0)" : style.border}
                strokeWidth={isActive || isFailed ? 2.5 : 1.5}
              />
              {isActive && (
                <rect
                  x={p.x - 3}
                  y={p.y - 3}
                  width={NODE_W + 6}
                  height={NODE_H + 6}
                  rx={14}
                  fill="none"
                  stroke="var(--pink,#e07aa0)"
                  strokeWidth={1}
                  opacity={0.4}
                  className="pfc-pulse"
                />
              )}
              <text x={p.x + 12} y={p.y + 24} fontSize={13} fontWeight={600} fill="var(--txt,#43222f)">
                {style.icon} {label}
              </text>
              <text x={p.x + 12} y={p.y + 44} fontSize={10.5} fill="var(--txt3,#9c8995)">
                {sub}
              </text>
              <text x={p.x + NODE_W - 8} y={p.y + 16} fontSize={9} fill="var(--txt3,#9c8995)" textAnchor="end" opacity={0.6}>
                #{p.id}
              </text>
            </g>
          );
        })}
      </svg>

      {/* 图例 */}
      <div className="pfc-legend">
        {Object.entries(KIND_STYLES).map(([kind, s]) => (
          <span key={kind} className="pfc-legend-item">
            <span className="pfc-legend-dot" style={{ background: s.border }} />
            {s.icon} {s.label}
          </span>
        ))}
      </div>
    </div>
  );
}

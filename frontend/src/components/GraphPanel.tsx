import { useEffect, useMemo, useState } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  Handle,
  Position,
  MarkerType,
  type NodeProps,
  type Node,
  type Edge,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { GRAPH_NODES, GRAPH_EDGES, NODE_META, aggregateNodeStats, type NodeKind } from "../lib/graphTopology";
import { useTrace } from "../store/trace";
import { useConsole } from "../store/console";
import { fetchSynapseStats } from "../lib/api";
import { fmtCny } from "../lib/pricing";
import type { SynapseEdge, TraceEvent } from "../types";

interface SynapseNodeData {
  label: string;
  kind: NodeKind;
  active: boolean;
  costCny: number;
  tokens: number;
  warns: number;
  hasErr: boolean;
  lastStatus: string;
  [key: string]: unknown;
}

function SynapseNode({ data }: NodeProps) {
  const d = data as unknown as SynapseNodeData;
  const meta = NODE_META[d.kind];
  const warn = d.warns > 0 || d.hasErr;
  const err = d.hasErr;
  const hasData = d.tokens > 0 || warn || d.active;
  return (
    <div
      className={
        "syn-node" +
        (meta.mech ? " mech" : "") +
        (d.active ? " active" : "") +
        (warn ? " warn" : "")
      }
      style={{ borderColor: meta.color }}
      title={meta.desc}
    >
      <Handle type="target" position={Position.Left} />
      <div className="syn-icon" style={{ background: meta.color }}>
        {meta.icon}
      </div>
      <div className="syn-label">{d.label}</div>
      {hasData && (
        <div className="syn-badges">
          {d.active && <span className="syn-badge live" title="当前正在执行">●</span>}
          {err ? (
            <span className="syn-badge st err" title="最近一次执行出错">✗</span>
          ) : d.tokens > 0 ? (
            <span className="syn-badge st ok" title="状态正常">✓</span>
          ) : null}
          {d.tokens > 0 && (
            <span className="syn-badge cost" title={`累计 ${d.tokens} token · 约 ${fmtCny(d.costCny)}`}>
              {d.costCny > 0 ? fmtCny(d.costCny) : `${d.tokens}t`}
            </span>
          )}
          {d.warns > 0 && (
            <span className="syn-badge warn" title={`机制层异常 ${d.warns} 次`}>
              ⚠{d.warns}
            </span>
          )}
        </div>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { synapse: SynapseNode };

/** 从 trace 事件流推导「当前正在执行的节点」：node_start 入栈、node_end 出栈，栈顶即活动节点。 */
function activeNodeFromEvents(events: TraceEvent[]): string | null {
  const stack: string[] = [];
  let active: string | null = null;
  for (const e of events) {
    if (e.event === "node_start" && e.node) {
      stack.push(e.node);
      active = e.node;
    } else if (e.event === "node_end") {
      stack.pop();
      active = stack[stack.length - 1] ?? null;
    } else if (e.event === "run_end") {
      stack.length = 0;
      active = null;
    }
  }
  return active;
}

/** 本轮（自最近 run_start 起）实际走过的节点序列 → 各边首次出现的顺序号（用于 ①② 路径徽章） */
function runPathOrder(events: TraceEvent[]): Map<string, number> {
  let start = 0;
  for (let i = 0; i < events.length; i++) if (events[i].event === "run_start") start = i;
  const seq: string[] = [];
  for (let i = start; i < events.length; i++) {
    const ev = events[i];
    if (ev.event === "node_start" && ev.node && seq[seq.length - 1] !== ev.node) seq.push(ev.node);
  }
  const m = new Map<string, number>();
  let order = 0;
  for (let i = 1; i < seq.length; i++) {
    const k = `${seq[i - 1]}>${seq[i]}`;
    if (!m.has(k)) m.set(k, ++order);
  }
  return m;
}
const CIRCLED = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"];

/* ================= 右侧：状态-突触图面板 =================
   设计态全图（graphTopology）+ 历史边权重（/api/synapse-stats，决定边颜色/粗细）
   + 实时活动节点（/api/trace 流，当前节点光环 + 脉冲其出发边）
   + 节点级成本/状态/异常内联（由 trace 事件按节点聚合，零点击常驻可见）。
   详情（LLM 输入/决策输出原文）统一在「轨迹」tab 内联展开，图谱只做 live 状态。 */
export default function GraphPanel() {
  const events = useTrace((s) => s.events);
  const model = useConsole((s) => s.settings.model);
  const [stats, setStats] = useState<SynapseEdge[]>([]);
  const active = useMemo(() => activeNodeFromEvents(events), [events]);

  const nodeStats = useMemo(() => aggregateNodeStats(events, model), [events, model]);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const d = await fetchSynapseStats();
        if (alive) setStats(d.edges);
      } catch {
        /* 权重未就绪时图仍可用（边显示为虚线灰） */
      }
    };
    load();
    const t = window.setInterval(load, 4000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  const statMap = useMemo(() => {
    const m = new Map<string, SynapseEdge>();
    for (const e of stats) m.set(`${e.from}>${e.to}`, e);
    return m;
  }, [stats]);

  const nodes: Node[] = useMemo(
    () =>
      GRAPH_NODES.map((n) => {
        const st = nodeStats.get(n.id);
        return {
          id: n.id,
          type: "synapse",
          position: { x: n.x, y: n.y },
          data: {
            label: n.label,
            kind: n.kind,
            active: n.id === active,
            costCny: st?.costCny ?? 0,
            tokens: st?.totalTokens ?? 0,
            warns: st?.warns ?? 0,
            hasErr: st?.hasErr ?? false,
            lastStatus: st?.lastStatus ?? "ok",
          } as SynapseNodeData,
        };
      }),
    [active, nodeStats]
  );

  const pathOrder = useMemo(() => runPathOrder(events), [events]);

  const edges: Edge[] = useMemo(
    () =>
      GRAPH_EDGES.map((e) => {
        const st = statMap.get(`${e.from}>${e.to}`);
        const ok = st ? st.ok_rate : null;
        const w = st ? Math.max(1.4, Math.min(5, Math.log2(st.count + 1) * 1.5)) : 1.2;
        // 主题化信用配色：绿=高信用 琥珀=中 红=低信用；低信用/无数据虚线淡化
        const color =
          ok == null
            ? "rgba(154,73,110,.30)"
            : ok >= 80
              ? "#6cb58f"
              : ok >= 60
                ? "#d9a95e"
                : "#d96a70";
        const dashed = ok == null || ok < 50;
        const live = active === e.from;
        const ord = pathOrder.get(`${e.from}>${e.to}`);
        const badge = ord ? (ord <= 10 ? CIRCLED[ord - 1] : `#${ord} `) + " " : "";
        const label = st
          ? `${badge}${e.label ? e.label + " " : ""}${st.count}·${st.ok_rate}%`
          : `${badge}${e.label ?? ""}`;
        return {
          id: `${e.from}->${e.to}`,
          source: e.from,
          target: e.to,
          label,
          animated: live,
          markerEnd: { type: MarkerType.ArrowClosed, color: live ? "#d4537e" : color },
          style: {
            stroke: live ? "#d4537e" : color,
            strokeWidth: live ? 3 : w,
            strokeDasharray: dashed ? "6 4" : undefined,
            opacity: live ? 1 : ok == null ? 0.6 : 0.9,
          },
        };
      }),
    [statMap, active, pathOrder]
  );

  return (
    <div id="graphWrap">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        minZoom={0.4}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        proOptions={{ hideAttribution: true }}
      >
        <Background color="#e9d5ee" gap={18} />
        <Controls showInteractive={false} />
        <MiniMap
          pannable
          zoomable
          nodeColor={(n) => NODE_META[(n.data as unknown as SynapseNodeData).kind].color}
        />
      </ReactFlow>
      <div id="graphLegend">
        <span>
          <i style={{ background: "#6cb58f" }} />
          高信用
        </span>
        <span>
          <i style={{ background: "#d9a95e" }} />
          中等
        </span>
        <span>
          <i style={{ background: "#d96a70" }} />
          低信用
        </span>
        <span>
          <i style={{ background: "rgba(154,73,110,.3)" }} />
          未执行
        </span>
        <span>
          <i style={{ background: "transparent", border: "2px dashed #d4537e" }} />
          本轮路径
        </span>
        <span>
          <i style={{ background: "transparent", border: "2px dashed #e0926a" }} />
          机制层
        </span>
        <span>
          <i style={{ background: "#d4537e", borderRadius: "50%" }} />
          当前节点
        </span>
        <span style={{ color: "var(--txt3)" }}>①② = 本轮实际经过顺序 · 虚线 = 低信用(&lt;50%)</span>
      </div>
    </div>
  );
}

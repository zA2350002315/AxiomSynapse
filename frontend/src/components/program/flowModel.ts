import type { Edge, Node } from "reactflow";
import type { ProgramDetail } from "../../types";

/* ============== 通用流程模型：节点元数据 + 拓扑布局（纯函数，无渲染） ==============
   编辑器（可写）与只读流程图共用同一套 kind 元数据与 BFS 分层布局，
   渲染统一交给 React Flow（开源），不再手写 SVG。 */

export type ProgramKind = "tool" | "llm" | "verify" | "hitl";
export type WorkflowKind = "start" | "llm_call" | "knowledge" | "code" | "branch" | "answer";
export type NodeKind = ProgramKind | WorkflowKind;
export type NodeStatus = "running" | "failed" | "completed" | null;

export interface BranchCase {
  id: string;
  conditions?: Array<{ left?: string; op?: string; right?: string }>;
}

export interface FlowNodeData {
  kind: NodeKind;
  tool?: string;
  prompt?: string;
  condition?: string;
  // 工作流扩展
  system?: string;
  template?: string;
  cases?: BranchCase[];
  default_case?: string;
  params?: Record<string, unknown>;
  code?: string;
  top_k?: number;
  max_tokens?: number;
  label: string;
  status?: NodeStatus;
}

export const KIND_META: Record<NodeKind, { color: string; icon: string; label: string }> = {
  // 程序模式
  tool: { color: "#7c9eff", icon: "🔧", label: "工具" },
  llm: { color: "#e07aa0", icon: "🧠", label: "推理" },
  verify: { color: "#1f9d61", icon: "✓", label: "验证" },
  hitl: { color: "#faad14", icon: "👤", label: "审批" },
  // Dify 工作流模式
  start: { color: "#1f9d61", icon: "▶", label: "开始" },
  llm_call: { color: "#e07aa0", icon: "🧠", label: "LLM" },
  knowledge: { color: "#8b6fd6", icon: "📚", label: "知识检索" },
  code: { color: "#d98a3d", icon: "</>", label: "代码" },
  branch: { color: "#3d9ad9", icon: "⑂", label: "IF/ELSE" },
  answer: { color: "#1f9d61", icon: "↥", label: "输出" },
};

export const KIND_ORDER: ProgramKind[] = ["tool", "llm", "verify", "hitl"];
export const WORKFLOW_ORDER: WorkflowKind[] = ["start", "llm_call", "knowledge", "code", "branch", "answer"];

export function asKind(s: string | undefined | null): NodeKind {
  return (s && (s in KIND_META) ? s : "llm") as NodeKind;
}

export function nodeLabel(kind: NodeKind, tool?: string, prompt?: string): string {
  const meta = KIND_META[kind];
  if (kind === "tool") return `🔧 ${tool || "选工具"}`;
  if (kind === "llm") return `🧠 ${prompt ? prompt.slice(0, 14) : "LLM"}`;
  if (kind === "llm_call") return `🧠 ${prompt ? prompt.slice(0, 12) : "LLM 单次"}`;
  if (kind === "branch") return "⑂ IF/ELSE";
  return `${meta.icon} ${meta.label}`;
}

const NODE_W = 168;
const NODE_H = 64;
const LAYER_GAP = 56;
const NODE_GAP = 20;
const PAD = 24;

type Artifact = ProgramDetail["artifact"];

/** BFS 分层布局：同层水平排列、自上而下；返回带坐标的 React Flow 节点与边。 */
export function layoutArtifact(
  artifact: Artifact,
  statusFor?: (id: string) => NodeStatus,
): { nodes: Node<FlowNodeData>[]; edges: Edge[] } {
  const srcNodes = artifact.nodes;
  const rawEdges = (artifact.edges ?? []) as string[][];
  if (srcNodes.length === 0) return { nodes: [], edges: [] };

  // 邻接表 / 入度
  const adj = new Map<string, string[]>();
  const inDeg = new Map<string, number>();
  srcNodes.forEach((n) => { adj.set(n.id, []); inDeg.set(n.id, 0); });
  rawEdges.forEach(([from, to]) => {
    if (adj.has(from) && adj.has(to)) {
      adj.get(from)!.push(to);
      inDeg.set(to, (inDeg.get(to) ?? 0) + 1);
    }
  });

  // 入口：入度为 0，否则首个节点
  let entry = srcNodes.find((n) => (inDeg.get(n.id) ?? 0) === 0)?.id ?? srcNodes[0].id;

  // BFS 定层
  const layer = new Map<string, number>([[entry, 0]]);
  const queue = [entry];
  while (queue.length) {
    const cur = queue.shift()!;
    for (const next of adj.get(cur) ?? []) {
      if (!layer.has(next)) { layer.set(next, layer.get(cur)! + 1); queue.push(next); }
    }
  }
  let maxLayer = Math.max(0, ...layer.values());
  srcNodes.forEach((n) => { if (!layer.has(n.id)) layer.set(n.id, ++maxLayer); });

  // 按层分组
  const groups = new Map<number, string[]>();
  srcNodes.forEach((n) => {
    const l = layer.get(n.id)!;
    (groups.get(l) ?? groups.set(l, []).get(l)!).push(n.id);
  });
  const byId = new Map(srcNodes.map((n) => [n.id, n]));

  const nodes: Node<FlowNodeData>[] = [];
  [...groups.keys()].sort((a, b) => a - b).forEach((l) => {
    const ids = groups.get(l)!;
    const rowW = ids.length * NODE_W + (ids.length - 1) * NODE_GAP;
    const startX = PAD + Math.max(0, (320 - rowW) / 2);
    ids.forEach((id, i) => {
      const raw = byId.get(id)!;
      const kind = asKind(raw.kind);
      const status = statusFor?.(id) ?? null;
      nodes.push({
        id,
        position: { x: startX + i * (NODE_W + NODE_GAP), y: PAD + l * (NODE_H + LAYER_GAP) },
        data: {
          kind,
          tool: raw.tool ?? undefined,
          prompt: raw.prompt ?? undefined,
          system: (raw as Record<string, unknown>).system as string | undefined,
          template: (raw as Record<string, unknown>).template as string | undefined,
          cases: (raw as Record<string, unknown>).cases as BranchCase[] | undefined,
          default_case: (raw as Record<string, unknown>).default_case as string | undefined,
          params: (raw as Record<string, unknown>).params as Record<string, unknown> | undefined,
          code: (raw as Record<string, unknown>).code as string | undefined,
          top_k: (raw as Record<string, unknown>).top_k as number | undefined,
          max_tokens: (raw as Record<string, unknown>).max_tokens as number | undefined,
          label: nodeLabel(kind, raw.tool ?? undefined, raw.prompt ?? undefined),
          status,
        },
        style: {
          borderColor: status === "failed" ? "#e24b4a"
            : status === "running" ? KIND_META[kind].color
            : KIND_META[kind].color,
          borderWidth: status && status !== "completed" ? 2 : 1,
          opacity: status === "completed" ? 0.75 : 1,
        },
        className: status ? `flow-status-${status}` : "",
      });
    });
  });

  const edges: Edge[] = rawEdges
    .filter((e) => adj.has(e[0]) && adj.has(e[1]))
    .map((e) => {
      const f = e[0], t = e[1], caseId = e[2];
      const active = statusFor?.(t) === "running";
      return {
        id: caseId ? `${f}-${t}-${caseId}` : `${f}-${t}`,
        source: f, target: t,
        label: caseId || undefined,
        animated: active,
        style: { stroke: active ? KIND_META.llm.color : undefined, strokeWidth: active ? 2 : 1 },
      };
    });

  return { nodes, edges };
}

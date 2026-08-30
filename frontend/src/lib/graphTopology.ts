/* ================= 状态-突触图 拓扑（静态定义） =================
   依据 app/agent_engine.py 的 _build_graph：各节点由 router 动态决定下一跳。
   这里给出「设计态」全图（所有可能的边），前端据此布局；
   运行时再由 /api/synapse-stats 的历史权重 + /api/trace 的实时节点活动叠加。 */

import type { TraceEvent } from "../types";
import { estimateCost } from "./pricing";

export type NodeKind = "planner" | "llm" | "approval" | "tool" | "verify" | "reflect" | "final" | "fan" | "mech";

export interface GNodeDef {
  id: string;
  kind: NodeKind;
  label: string;
  x: number;
  y: number;
  entry?: boolean;
}

export interface GEdgeDef {
  from: string;
  to: string;
  label?: string;
}

export const GRAPH_NODES: GNodeDef[] = [
  { id: "planner_node", kind: "planner", label: "规划 Planner", x: 20, y: 30, entry: true },
  { id: "llm_node", kind: "llm", label: "推理 LLM", x: 20, y: 220 },
  { id: "fan_node", kind: "fan", label: "并行 Fan", x: 170, y: 120 },
  { id: "approval_node", kind: "approval", label: "审批 HITL", x: 320, y: 70 },
  { id: "tool_node", kind: "tool", label: "工具 Tool", x: 320, y: 220 },
  { id: "verify_node", kind: "verify", label: "验证 Verify", x: 320, y: 300 },
  { id: "reflect_node", kind: "reflect", label: "反思 Reflect", x: 320, y: 370 },
  { id: "final_node", kind: "final", label: "收尾 Final", x: 620, y: 220 },
  /* —— 架构优化(9913886)新增机制层：非路由节点，挂于宿主节点旁作架构标注 —— */
  { id: "mech_write_gate", kind: "mech", label: "写承诺门", x: 180, y: 300 },
  { id: "mech_rules", kind: "mech", label: "自我改进规则库", x: 180, y: 392 },
  { id: "mech_compress", kind: "mech", label: "上下文压缩", x: 180, y: 484 },
  { id: "mech_asi", kind: "mech", label: "输入隔离 ASI01", x: 485, y: 300 },
  { id: "mech_credit", kind: "mech", label: "信用归因", x: 485, y: 140 },
];

export const GRAPH_EDGES: GEdgeDef[] = [
  { from: "planner_node", to: "llm_node" },
  { from: "planner_node", to: "fan_node", label: "并行组" },
  { from: "fan_node", to: "llm_node", label: "汇聚" },
  { from: "llm_node", to: "approval_node", label: "敏感" },
  { from: "llm_node", to: "tool_node" },
  { from: "llm_node", to: "reflect_node", label: "完成" },
  { from: "llm_node", to: "final_node", label: "结束" },
  { from: "reflect_node", to: "llm_node", label: "修订" },
  { from: "reflect_node", to: "final_node" },
  { from: "tool_node", to: "verify_node" },
  { from: "verify_node", to: "llm_node", label: "通过/修正" },
  { from: "approval_node", to: "tool_node", label: "通过" },
  { from: "approval_node", to: "final_node", label: "驳回" },
  /* —— 机制层连线（无运行时权重，恒为灰虚线，标识架构归属） —— */
  { from: "llm_node", to: "mech_write_gate", label: "含写承诺门·幻觉提醒·拒绝检测" },
  { from: "mech_write_gate", to: "llm_node", label: "该写未写则退回" },
  { from: "llm_node", to: "mech_rules", label: "注入自我改进规则" },
  { from: "llm_node", to: "mech_compress", label: "超预算压缩上下文" },
  { from: "tool_node", to: "mech_asi", label: "工具输出输入隔离" },
  { from: "final_node", to: "mech_credit", label: "信用归因·误差回传" },
];

export interface NodeMeta {
  color: string;
  icon: string;
  desc: string;
  mech?: boolean;
}

export const NODE_META: Record<NodeKind, NodeMeta> = {
  // 节点色 = 梦幻粉紫主题同族低饱和九色（互异），与全局 token 对齐；不再使用 Tailwind 原色
  planner: { color: "#8f86d8", icon: "🧭", desc: "拆解用户目标为执行计划" },
  llm: { color: "#d4537e", icon: "🧠", desc: "LLM 推理 / 决策下一步" },
  approval: { color: "#d9a95e", icon: "✋", desc: "敏感工具人工审批" },
  tool: { color: "#7fa8c9", icon: "🔧", desc: "执行工具调用" },
  verify: { color: "#6cb58f", icon: "✅", desc: "客观校验工具产出（verify-then-commit）" },
  reflect: { color: "#b48ec9", icon: "🪞", desc: "反思评估，必要时修订" },
  final: { color: "#55a583", icon: "🏁", desc: "生成最终回复" },
  fan: { color: "#c98a6b", icon: "⇶", desc: "并发执行可并行子任务（fan-out / fan-in 汇聚）" },
  mech: { color: "#9a8fb0", icon: "⚙", desc: "9913886 架构优化新增机制层（非路由节点，标注于宿主节点旁）", mech: true },
};

/** 单节点运行时聚合统计（由 trace 事件推导，供突触图内联成本/异常 + 详情抽屉）。 */
export interface NodeRuntimeStat {
  node: string;
  runs: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  costCny: number;
  priceKnown: boolean;
  warns: number;
  lastDur: number;
  lastStatus: string;
  lastStep: number;
  /** 最近一次 input/output 原文（有界，供详情抽屉） */
  lastInput?: string;
  lastOutput?: string;
  hasErr: boolean;
}

/** 由 trace 事件按节点聚合出运行时统计。缺 usage/warns 时优雅降级。 */
export function aggregateNodeStats(events: TraceEvent[], model?: string): Map<string, NodeRuntimeStat> {
  const m = new Map<string, NodeRuntimeStat>();
  let prevWarns = 0;
  for (const e of [...events].sort((a, b) => a.ts.localeCompare(b.ts))) {
    if (e.event !== "node_end" || !e.node) continue;
    let s = m.get(e.node);
    if (!s) {
      s = {
        node: e.node, runs: 0, promptTokens: 0, completionTokens: 0, totalTokens: 0,
        costCny: 0, priceKnown: true, warns: 0, lastDur: 0, lastStatus: "ok",
        lastStep: e.step ?? 0, hasErr: false,
      };
      m.set(e.node, s);
    }
    s.runs += 1;
    s.lastDur = e.duration_ms || 0;
    s.lastStatus = e.status || "ok";
    s.lastStep = e.step ?? s.lastStep;
    if (e.status === "error") s.hasErr = true;
    const u = e.usage;
    if (u) {
      s.promptTokens += u.prompt_tokens || 0;
      s.completionTokens += u.completion_tokens || 0;
      s.totalTokens += u.total_tokens || 0;
      const est = estimateCost(u.prompt_tokens || 0, u.completion_tokens || 0, model);
      s.costCny += est.cost;
      s.priceKnown = s.priceKnown && est.known;
    }
    if (e.warns && e.warns > prevWarns) s.warns += e.warns - prevWarns;
    prevWarns = e.warns || prevWarns;
    if (e.input) s.lastInput = e.input;
    if (e.output) s.lastOutput = e.output;
  }
  return m;
}

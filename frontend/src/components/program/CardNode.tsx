import { memo, type CSSProperties } from "react";
import { Handle, Position, type NodeProps } from "reactflow";
import {
  Play, Brain, BookOpen, Code, GitBranch, Reply,
  Wrench, CheckCircle, UserRound, type LucideIcon,
} from "lucide-react";
import { KIND_META, type FlowNodeData, type NodeKind } from "./flowModel";

/* ============== 卡片式节点（n8n / Dify 风格） ==============
   左侧 3px 彩色竖条 + 图标 + 标题 + 右侧状态指示灯；
   下方摘要行；连接点为带光晕的圆点。 */

const KIND_ICON: Record<NodeKind, LucideIcon> = {
  start: Play, llm_call: Brain, knowledge: BookOpen, code: Code,
  branch: GitBranch, answer: Reply,
  tool: Wrench, llm: Brain, verify: CheckCircle, hitl: UserRound,
};

function summary(d: FlowNodeData): string {
  switch (d.kind) {
    case "start": return "接收用户输入";
    case "llm_call": return d.prompt ? d.prompt.slice(0, 30) : "单次 LLM 调用";
    case "knowledge": return `Top ${d.top_k ?? 4}${d.prompt ? ` · ${d.prompt.slice(0, 16)}` : ""}`;
    case "code": return "受限 Python 执行";
    case "branch": return `${d.cases?.length ?? 0} 个分支${d.default_case ? `，否则 ${d.default_case}` : ""}`;
    case "answer": return d.template ? d.template.slice(0, 30) : "输出结果";
    case "tool": return d.tool || "选择工具";
    case "llm": return d.prompt ? d.prompt.slice(0, 30) : "LLM 推理";
    case "verify": return "结果校验";
    case "hitl": return "等待人工审批";
    default: return "";
  }
}

function CardNode({ data, selected }: NodeProps) {
  const d = data as FlowNodeData;
  const color = KIND_META[d.kind].color;
  const Icon = KIND_ICON[d.kind];
  const noTarget = d.kind === "start";
  const noSource = d.kind === "answer";
  const status = (d as any).status as string | undefined; // running / completed / failed

  return (
    <div
      className={"wf-card" + (selected ? " selected" : "") + (status ? ` wf-${status}` : "")}
      style={{ "--wf": color } as CSSProperties}
    >
      {/* 左侧彩色竖条 */}
      <div className="wf-bar" style={{ background: color }} />

      {!noTarget && (
        <Handle type="target" position={Position.Top} className="wf-handle" />
      )}

      <div className="wf-card-head">
        <span className="wf-chip" style={{ background: `${color}1a`, color }}>
          <Icon size={14} strokeWidth={2.2} />
        </span>
        <span className="wf-card-title">{KIND_META[d.kind].label}</span>
        {/* 状态指示灯 */}
        {status && <span className={`wf-dot wf-dot-${status}`} />}
      </div>

      <div className="wf-card-sub">{summary(d)}</div>

      {!noSource && (
        <Handle type="source" position={Position.Bottom} className="wf-handle" />
      )}
    </div>
  );
}

export default memo(CardNode);

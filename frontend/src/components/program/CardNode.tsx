import { memo, type CSSProperties } from "react";
import { Handle, Position, type NodeProps } from "reactflow";
import {
  Play, Brain, BookOpen, Code, GitBranch, Reply,
  Wrench, CheckCircle, UserRound, type LucideIcon,
} from "lucide-react";
import { KIND_META, type FlowNodeData, type NodeKind } from "./flowModel";

/* ============== 卡片式节点（Dify / n8n 风格） ==============
   顶部彩色图标块 + 标题，下方一行灰色摘要；
   连接点为小圆点；选中由 .selected 描边。 */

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

  return (
    <div className={"wf-card" + (selected ? " selected" : "")}
      style={{ "--wf": color } as CSSProperties}>
      {!noTarget && (
        <Handle type="target" position={Position.Top} className="wf-handle" />
      )}
      <div className="wf-card-head">
        <span className="wf-chip" style={{ background: `${color}1f`, color }}>
          <Icon size={13} strokeWidth={2.2} />
        </span>
        <span className="wf-card-title">{KIND_META[d.kind].label}</span>
      </div>
      <div className="wf-card-sub">{summary(d)}</div>
      {!noSource && (
        <Handle type="source" position={Position.Bottom} className="wf-handle" />
      )}
    </div>
  );
}

export default memo(CardNode);

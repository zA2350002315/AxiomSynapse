import { ListTodo, Check, CircleDot } from "../../lib/icons";
import type { PlanStep } from "../../types";

/* 执行计划卡片：planner 产物 + 完成勾——计划从"引擎内部状态"变成用户可见的进度 */
export function PlanCard({ plan }: { plan: PlanStep[] }) {
  if (!plan.length) return null;
  const done = plan.filter((p) => p.done).length;
  return (
    <div className="plan-card">
      <div className="plan-head"><ListTodo size={14} /> 执行计划（{done}/{plan.length} 完成）</div>
      {plan.map((p, i) => (
        <div className={"plan-step" + (p.done ? " ok" : "")} key={i}>
          <span className="plan-tick">{p.done ? <Check size={12} /> : <CircleDot size={12} />}</span>
          <span>
            {p.goal}
            {p.expect_tools?.length ? <em className="plan-tools"> · {p.expect_tools.join(", ")}</em> : null}
          </span>
        </div>
      ))}
    </div>
  );
}

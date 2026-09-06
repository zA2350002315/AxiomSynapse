import { useTrace } from "../../store/trace";
import { Brain, Wrench, AlertTriangle, Search, Settings, Check, X } from "../../lib/icons";

/* 引擎活动 chip：流式期间显示引擎此刻在干什么——消费 trace 事件流的最后一拍。
   node_start → 进行时态（思考中/执行工具中/等待审批）；node_end 带工具 → 一拍完成
   回执（工具名 · 耗时）。数据经 SSE 实时推送（trace store），气泡不再"静默忙碌"。 */
export function ActivityChip({ streaming }: { streaming?: boolean }) {
  const last = useTrace((s) => s.events[s.events.length - 1]);
  if (!last) { if (streaming) return <div className="act-chip" role="status"><Brain size={13} /> 思考中…</div>; return null; }
  let icon = <Settings size={13} />;
  let text = "";
  if (last.event === "node_start") {
    const n = last.node || "";
    if (n.includes("llm") || n.includes("planner")) { icon = <Brain size={13} />; text = "思考中…"; }
    else if (n.includes("tool")) { icon = <Wrench size={13} />; text = "执行工具中…"; }
    else if (n.includes("approval")) { icon = <AlertTriangle size={13} />; text = "等待审批"; }
    else if (n.includes("verify")) { icon = <Search size={13} />; text = "验证产出…"; }
    else { icon = <Settings size={13} />; text = n ? `执行 ${n}…` : "工作中…"; }
  } else if (last.event === "node_end" && last.tool) {
    icon = last.tool.ok === false ? <X size={13} /> : <Check size={13} />;
    const dur = last.duration_ms;
    text = `${last.tool.name}${dur ? ` · ${dur < 1000 ? `${Math.round(dur)}ms` : `${(dur / 1000).toFixed(1)}s`}` : ""}`;
  } else {
    return null;
  }
  return (
    <div className="act-chip" role="status">
      {icon} {text}
    </div>
  );
}


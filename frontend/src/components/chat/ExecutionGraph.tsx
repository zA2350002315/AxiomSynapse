import { useId, useMemo, useState } from "react";
import type { TraceEvent } from "../../types";
import { executionTurnNodes, executionLabel } from "../../lib/executionGraph";
import { Activity, ChevronDown, Check, Circle, Loader2, AlertCircle } from "../../lib/icons";
import "../../styles/execution-graph.css";

function hasFailure(event: TraceEvent) {
  return event.status === "error" || event.tool?.ok === false || !!event.tool?.calls?.some((call) => call.ok === false);
}

export function ExecutionGraph({ events = [], streaming = false, onOpenArtifacts }: { events?: TraceEvent[]; streaming?: boolean; onOpenArtifacts?: () => void }) {
  const thread = events[0]?.thread_id || "";
  const nodes = useMemo(() => executionTurnNodes(events, thread), [events, thread]);
  const [open, setOpen] = useState(streaming);
  const [selected, setSelected] = useState<string | null>(null);
  const id = useId();
  if (!streaming && !nodes.length) return null;
  const lastStart = events.map((event) => event.event).lastIndexOf("run_start");
  const runEnded = events.slice(Math.max(0, lastStart)).some((event) => event.event === "run_end");
  const running = !runEnded && nodes[nodes.length - 1]?.event.event === "node_start" ? nodes[nodes.length - 1] : undefined;
  const inspected = nodes.find((node) => node.id === selected);
  const failed = events.some((event) => event.status === "error") || nodes.some(({ event }) => hasFailure(event));

  return <section className="execution-graph" aria-label="本轮执行过程">
    <button className="execution-graph-toggle" type="button" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}>
      <span className="execution-graph-mark"><Activity size={15} /></span>
      <span className="execution-graph-heading"><strong>执行过程</strong><small>{streaming ? (running ? executionLabel(running.event.node || "") : nodes.length ? "接收输出中" : "等待执行事件") : failed ? "过程含异常" : "查看本轮轨迹"}</small></span>
      {nodes.length > 0 && <span className="execution-graph-count">{nodes.length} 步</span>}
      <ChevronDown size={14} className={open ? "turned" : ""} />
    </button>
    {open && <div id={id} className="execution-graph-body">
      <div className="execution-graph-scroll"><div className="execution-graph-track">
        {!nodes.length && <p className="execution-graph-empty">等待执行事件…</p>}
        {nodes.map(({ id: key, event }, index) => {
          const error = hasFailure(event);
          const active = streaming && running?.id === key;
          return <div className="execution-graph-item" key={key}>
            {index > 0 && <span className={"execution-graph-edge" + (active ? " flowing" : "")} aria-hidden="true" />}
            <button type="button" className={"execution-graph-node" + (active ? " running" : "") + (error ? " failed" : "") + (selected === key ? " selected" : "")}
              aria-pressed={selected === key} onClick={() => setSelected(selected === key ? null : key)}>
              <span className="execution-graph-node-top"><span className="execution-graph-index">{String(index + 1).padStart(2, "0")}</span>
                <span className="execution-graph-icon">{error ? <AlertCircle size={14} /> : active ? <Loader2 size={14} className="graph-spin" /> : event.event === "node_end" ? <Check size={14} /> : <Circle size={14} />}</span></span>
              <strong>{executionLabel(event.node || "")}</strong>
              <small>{error ? "异常" : active ? "进行中" : event.event === "node_end" ? (event.duration_ms != null ? `${(event.duration_ms / 1000).toFixed(1)}s` : "已结束") : "未结束"}</small>
            </button>
          </div>;
        })}
      </div></div>
      {inspected && <div className="execution-graph-detail">
        <div className="execution-graph-detail-title"><strong>{executionLabel(inspected.event.node || "")}</strong><span>{hasFailure(inspected.event) ? "异常" : inspected.event.event === "node_end" ? "节点已结束" : streaming && running?.id === inspected.id ? "进行中" : "未结束"}</span></div>
        {inspected.event.tool && <div className="execution-graph-tool">
          {(inspected.event.tool.calls?.length ? inspected.event.tool.calls : [inspected.event.tool]).map((call, index) => <div className="execution-graph-call" key={index}>
            <div><strong>{call.name || "工具"}</strong><span>{call.ok === true ? "完成" : call.ok === false ? "失败" : "状态未知"}</span></div>
            {"result_preview" in call && call.result_preview && <pre>{call.result_preview}</pre>}
            {call.error && <pre>{call.error}</pre>}
          </div>)}
        </div>}
        {!inspected.event.tool && <p>{inspected.event.duration_ms != null ? `耗时 ${(inspected.event.duration_ms / 1000).toFixed(2)} 秒` : "等待节点结果"}</p>}
      </div>}
      {!streaming && onOpenArtifacts && <button className="execution-graph-artifacts" type="button" onClick={onOpenArtifacts}>查看会话产物 <span aria-hidden="true">↗</span></button>}
    </div>}
  </section>;
}

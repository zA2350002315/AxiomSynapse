import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useConsole } from "../../store/console";
import { useTrace } from "../../store/trace";
import { executionNodes, executionLabel } from "../../lib/executionGraph";
import { Activity, ChevronDown, Check, Circle, Loader2, AlertCircle } from "../../lib/icons";
import "../../styles/execution-graph.css";

export function ExecutionGraph() {
  const active = useConsole((s) => s.active);
  const busy = useConsole((s) => !!s.active && s.busyThreads.has(s.active));
  const events = useTrace((s) => s.events);
  const after = useTrace((s) => s.sendStart);
  const nodes = useMemo(() => executionNodes(events,active || "",busy ? after : 0),[events,active,busy,after]);
  const [open,setOpen] = useState(false);
  const [selected,setSelected] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => { setSelected(null); setOpen(false); },[active]);
  useEffect(() => { if (busy) setOpen(true); },[busy]);
  useEffect(() => { if (busy && open && scrollRef.current) scrollRef.current.scrollTo({left:scrollRef.current.scrollWidth,behavior:window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"}); },[busy,open,nodes.length]);
  if (!busy && !nodes.length) return null;
  const running = [...nodes].reverse().find((node) => node.event.event === "node_start");
  const inspected = nodes.find((node) => node.id === selected);
  const failed = nodes.some((node) => node.event.error || node.event.status === "error" || node.event.tool?.ok === false);
  return <section className="execution-graph" aria-label="图引擎执行过程">
    <button className="execution-graph-toggle" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
      <Activity size={15} /><span>执行过程</span><small>{busy ? (running ? executionLabel(running.event.node || "") : "等待执行事件") : failed ? "执行含异常" : "执行记录"}</small>
      <span className="execution-graph-count">{nodes.length} 个节点</span><ChevronDown size={14} className={open ? "turned" : ""} />
    </button>
    {open && <div id={id} className="execution-graph-body">
      <div className="execution-graph-scroll" ref={scrollRef}>
        <div className="execution-graph-track">
          {!nodes.length && <p className="execution-graph-empty">收到执行事件后将在这里显示，不预设运行步骤。</p>}
          {nodes.map(({id:key,event},index) => {
            const error = !!event.error || event.status === "error" || event.tool?.ok === false;
            const running = busy && event.event === "node_start";
            return <div className="execution-graph-item" key={key}>
              {index > 0 && <span className={"execution-graph-edge" + (running ? " flowing" : "")} aria-hidden="true" />}
              <button className={"execution-graph-node" + (running ? " running" : "") + (error ? " failed" : "") + (selected === key ? " selected" : "")} aria-pressed={selected === key} onClick={() => setSelected(selected === key ? null : key)} title={event.node}>
                <span className="execution-graph-icon">{error ? <AlertCircle size={15} /> : running ? <Loader2 size={15} className="graph-spin" /> : event.event === "node_end" ? <Check size={15} /> : <Circle size={15} />}</span>
                <strong>{executionLabel(event.node || "")}</strong><small>{running ? "运行中" : event.duration_ms != null ? (event.duration_ms / 1000).toFixed(1) + "s" : event.event === "node_end" ? "已结束" : "已中断"}</small>
              </button>
            </div>;
          })}
        </div>
      </div>
      {inspected && <div className="execution-graph-detail"><strong>{executionLabel(inspected.event.node || "")}</strong><span>步骤 {inspected.event.step ?? "—"}</span>{inspected.event.tool && <span>工具：{inspected.event.tool.name}</span>}{inspected.event.duration_ms != null && <span>耗时 {(inspected.event.duration_ms/1000).toFixed(2)}s</span>}<span>{inspected.event.error || inspected.event.status === "error" || inspected.event.tool?.ok === false ? "异常，请在任务面板查看详情" : inspected.event.event === "node_end" ? "节点已结束" : busy ? "正在执行" : "运行已结束"}</span></div>}
      <p className="execution-graph-note">图中展示实际执行节点与工具状态。</p>
    </div>}
  </section>;
}

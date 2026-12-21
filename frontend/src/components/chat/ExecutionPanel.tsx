import { memo, useEffect, useMemo, useRef, useState } from "react";
import { shallow } from "zustand/shallow";
import { useConsole } from "../../store/console";
import { useTrace } from "../../store/trace";
import { useUi } from "../../store/ui";
import { fetchArtifacts } from "../../lib/api";
import { currentExecution, executionContext } from "../../lib/execution";
import { Button, Skeleton, Tabs } from "../ui";
import { ChevronRight, FileText, RotateCcw, Wrench, X } from "../../lib/icons";
import type { Artifact } from "../../types";

const nodeLabel = (name: string) => ({
  planner_node: "规划任务", llm_node: "分析与决策", tool_node: "执行工具",
  verify_node: "检查结果", final_node: "整理交付", approval_node: "等待审批",
}[name] || name);

type PanelTab = "task-tools" | "task-files";
const EMPTY_EVENTS: never[] = [];

export default memo(function ExecutionPanel() {
  const { active, busy, messageId, pending, stopped, duration, task } = useConsole(executionContext, shallow);
  const open = useUi((state) => state.executionOpen);
  const storeTab = useUi((state) => state.executionTab);
  const events = useTrace((state) => open ? state.events : EMPTY_EVENTS);
  const setOpen = useUi((state) => state.setExecutionOpen);
  const confirmMsg = useUi((state) => state.confirmMsg);
  const openFileInDock = useUi((state) => state.openFileInDock);
  const [tab, setTabState] = useState<PanelTab>(storeTab);
  const setTab = (next: PanelTab) => {
    setTabState(next);
    useUi.setState({ executionTab: next });
  };
  useEffect(() => { setTabState(storeTab); }, [storeTab]);

  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [loading, setLoading] = useState(false);
  const drawerRef = useRef<HTMLElement>(null);
  const execution = useMemo(() => currentExecution(events, active || ""), [events, active]);

  useEffect(() => {
    if (drawerRef.current) drawerRef.current.inert = !open;
    if (open && window.matchMedia("(max-width: 760px)").matches) {
      drawerRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
    }
  }, [open]);

  useEffect(() => { setTabState("task-tools"); }, [active]);
  useEffect(() => () => setOpen(false), [setOpen]);
  useEffect(() => {
    if (!messageId) setOpen(false);
  }, [messageId, setOpen]);

  useEffect(() => {
    if (!active || !open) return;
    let cancelled = false;
    setLoading(true);
    fetchArtifacts({ thread_id: active })
      .then((res) => { if (!cancelled) setArtifacts(res.items || []); })
      .catch(() => { if (!cancelled) setArtifacts([]); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [active, open, busy, messageId]);

  if (!active || !messageId) return null;

  const tools = execution.steps.filter((event) => event.tool).map((event) => ({
    name: event.tool!.name,
    ok: event.tool!.ok,
    error: event.tool!.error,
    result: event.output || "",
  }));
  const failed = tools.some((tool) => tool.ok === false) || execution.failed;
  const status = pending ? "等待你的审批" : busy ? "任务执行中" : failed ? "需要处理"
    : stopped ? "任务已停止" : artifacts.length ? "已生成产物" : "本轮执行记录";
  const tone = pending || (!busy && failed) ? "attention" : busy ? "active" : "idle";

  const returnToChat = () => {
    setOpen(false);
    requestAnimationFrame(() => document.getElementById("msgInput")?.focus());
  };
  const close = () => {
    const focusedInside = drawerRef.current?.contains(document.activeElement);
    setOpen(false);
    if (focusedInside) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>(".task-panel-trigger")?.focus());
  };

  return (
    <aside
      className="task-drawer"
      id="task-drawer"
      ref={drawerRef}
      role="complementary"
      aria-hidden={!open}
      data-open={open}
      aria-labelledby="task-drawer-title"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !confirmMsg) { event.preventDefault(); event.stopPropagation(); close(); }
      }}
    >
      <header className="task-drawer-head">
        <h2 id="task-drawer-title">本轮任务</h2>
        <Button size="icon" icon={<X size={18} />} title="关闭任务面板" onClick={close} />
      </header>
      <div className="task-drawer-context">
        <span className={`task-state ${tone}`}><i />{status}</span>
        <p title={task}>{task}</p>
      </div>
      <Tabs
        value={tab}
        onChange={setTab}
        variant="line"
        options={[
          { id: "task-tools", label: "执行" },
          { id: "task-files", label: artifacts.length ? `产物 ${artifacts.length}` : "产物" },
        ]}
      />
      <div
        className="task-drawer-body"
        role="tabpanel"
        id={`tab-panel-${tab}`}
        aria-label={tab === "task-tools" ? "执行记录" : "产物列表"}
        tabIndex={0}
      >
        {tab === "task-tools" && (
          <>
            {(pending || stopped) && (
              <div className="task-notice">
                <RotateCcw size={17} />
                <div>
                  <strong>{pending ? "这一步需要你确认" : "执行已停止"}</strong>
                  <p>{pending ? "返回对话查看工具参数，批准或拒绝本次操作。" : "已有结果会保留，可在对话中说明下一步。"}</p>
                  <Button size="sm" onClick={returnToChat}>返回对话</Button>
                </div>
              </div>
            )}
            <div className="task-run-summary">
              <span>{busy ? nodeLabel(execution.current || "正在准备") : `${tools.length} 次工具调用`}</span>
              <span>{duration != null ? `${duration.toFixed(1)}s` : ""}</span>
            </div>
            {!!artifacts.length && (
              <button className="task-result-link" onClick={() => setTab("task-files")}>
                <FileText size={15} />
                <span>{artifacts.length} 个产物可查看</span>
                <ChevronRight size={14} />
              </button>
            )}
            <div className="task-section-heading">
              <div>
                <h3>工具与结果</h3>
                <p>展开一条调用，查看实际返回内容。</p>
              </div>
              {busy && <span className="task-state active"><i />实时更新</span>}
            </div>
            {tools.length === 0 && (
              <div className="task-empty">
                <Wrench size={28} />
                <strong>{busy ? "正在等待工具调用" : "本轮没有工具调用"}</strong>
                <p>{busy ? "有新结果时会自动显示在这里。" : "纯对话无需调用工具，回复保留在对话中。"}</p>
              </div>
            )}
            <div className="task-tool-list">
              {tools.map((tool, index) => (
                <details key={`${tool.name}-${index}`} className="task-tool" data-failed={tool.ok === false}>
                  <summary>
                    <span className="task-tool-index">{String(index + 1).padStart(2, "0")}</span>
                    <Wrench size={14} />
                    <code>{tool.name}</code>
                    <span className="task-tool-status">{tool.ok === true ? "成功" : tool.ok === false ? "失败" : "待确认"}</span>
                    <ChevronRight size={14} />
                  </summary>
                  <pre>{tool.error || tool.result || "工具已返回，详细结果请查看对话。"}</pre>
                </details>
              ))}
            </div>
          </>
        )}
        {tab === "task-files" && (
          <>
            <div className="task-section-heading">
              <div>
                <h3>本会话产物</h3>
                <p>点击文件产物可在右侧工作台直接预览与编辑。</p>
              </div>
            </div>
            {loading ? (
              <div className="task-loading" role="status"><Skeleton variant="list" rows={3} /></div>
            ) : artifacts.length === 0 ? (
              <div className="task-empty">
                <FileText size={28} />
                <strong>{busy ? "产物将在执行结束后显示" : "本会话暂无产物"}</strong>
                <p>可以让智能体生成文件或代码，再来查看。</p>
                <Button size="sm" onClick={returnToChat}>返回对话</Button>
              </div>
            ) : (
              artifacts.map((item) => (
                <div className="task-file" key={item.id}>
                  <span className="task-file-icon"><FileText size={19} /></span>
                  <div className="task-file-name">
                    <strong title={item.uri || item.name}>{item.name}</strong>
                    <span>{item.type_label || item.type}</span>
                  </div>
                  {item.uri && (
                    <Button size="sm" onClick={() => { openFileInDock(item.uri); close(); }}>打开</Button>
                  )}
                </div>
              ))
            )}
          </>
        )}
      </div>
    </aside>
  );
});

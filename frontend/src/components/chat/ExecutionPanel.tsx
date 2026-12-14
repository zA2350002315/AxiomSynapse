import { memo, useEffect, useMemo, useRef, useState } from "react";
import { shallow } from "zustand/shallow";
import { useConsole } from "../../store/console";
import { useTrace } from "../../store/trace";
import { askConfirm, toast, useUi } from "../../store/ui";
import {
  fetchTaskExecution, inspectTaskArtifact, recoverSession,
  programPost, type TaskExecution, type TaskArtifact,
} from "../../lib/api";
import { currentExecution, executionContext, programOutcome, taskNoticeAction } from "../../lib/execution";
import { Button, Skeleton, Tabs } from "../ui";
import { AppRenderer } from "../AppRenderer";
import {
  AlertTriangle, ChevronRight, Download, FileText,
  Layers, RefreshCw, RotateCcw, Shield, Trash2, Wrench, X,
} from "../../lib/icons";
import type { ProgramSummary } from "../../types";

const nodeLabel = (name: string) => ({
  planner_node: "规划任务", llm_node: "分析与决策", tool_node: "执行工具",
  verify_node: "检查结果", final_node: "整理交付", approval_node: "等待审批",
}[name] || name);
const fileSize = (size: number) => size < 1024 ? `${size} B`
  : size < 1048576 ? `${(size / 1024).toFixed(1)} KB` : `${(size / 1048576).toFixed(1)} MB`;
type PanelTab = "task-tools" | "task-files" | "task-programs";
const EMPTY_EVENTS: never[] = [];

export default memo(function ExecutionPanel() {
  const { active, busy, messageId, pending, stopped, duration, task } = useConsole(executionContext, shallow);
  const open = useUi((state) => state.executionOpen);
  const storeTab = useUi((state) => state.executionTab);
  const events = useTrace((state) => open && busy ? state.events : EMPTY_EVENTS);
  const setOpen = useUi((state) => state.setExecutionOpen);
  const confirmMsg = useUi((state) => state.confirmMsg);
  const [tab, setTabState] = useState<PanelTab>(storeTab);
  const setTab = (next: PanelTab) => {
    setTabState(next);
    useUi.setState({ executionTab: next });
  };
  useEffect(() => { setTabState(storeTab); }, [storeTab]);
  const [data, setData] = useState<{ session: TaskExecution; programs: ProgramSummary[] } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [working, setWorking] = useState<string | null>(null);
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof inspectTaskArtifact>> | null>(null);
  const [programScope, setProgramScope] = useState<"session" | "all">("session");
  const [reload, setReload] = useState(0);
  const scope = useRef(0);
  const loaded = useRef("");
  const inflight = useRef("");
  const drawerRef = useRef<HTMLElement>(null);
  const previewRef = useRef<HTMLElement>(null);
  const execution = useMemo(() => currentExecution(events, active || ""), [events, active]);
  useEffect(() => {
    if (drawerRef.current) drawerRef.current.inert = !open;
    if (open && window.matchMedia("(max-width: 760px)").matches) drawerRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
  }, [open]);
  useEffect(() => {
    if (preview && open && (drawerRef.current?.contains(document.activeElement) || document.activeElement === document.body)) previewRef.current?.focus();
  }, [preview]);
  useEffect(() => { setTabState("task-tools"); }, [active]);
  useEffect(() => () => setOpen(false), [setOpen]);
  useEffect(() => {
    scope.current += 1;
    loaded.current = ""; inflight.current = "";
    setPreview(null);
    setWorking(null); setError("");
    setData((current) => current?.session.thread_id === active ? current : null);
    setLoading(false);
    if (!messageId) setOpen(false);
    return () => { scope.current += 1; };
  }, [active, busy, messageId, setOpen]);
  useEffect(() => {
    if (!active || !messageId || busy || !open) return;
    const key = `${active}:${messageId}:${reload}`;
    if (loaded.current === key || inflight.current === key) return;
    const request = scope.current;
    inflight.current = key;
    setError("");
    setLoading(true);
    fetchTaskExecution(active).then((value) => {
      if (request !== scope.current) return;
      loaded.current = key;
      setData(value);
    }).catch((reason) => { if (request === scope.current) setError(reason.message || "执行记录暂时无法读取"); })
      .finally(() => { if (request === scope.current) { inflight.current = ""; setLoading(false); } });
  }, [active, busy, messageId, open, reload]);

  const view = !busy && loaded.current === `${active}:${messageId}:${reload}`
    && data?.session.thread_id === active ? data.session : null;
  const programs = data?.session.thread_id === active ? data.programs.filter((program) => program.source_thread === active) : [];
  const allPrograms = data?.session.thread_id === active ? data.programs : [];
  const visiblePrograms = programScope === "all" ? allPrograms : programs;
  const refresh = () => setReload((value) => value + 1);
  const perform = async (key: string, action: () => Promise<unknown>, message?: string) => {
    const request = scope.current;
    setWorking(key); setError("");
    try {
      await action();
      if (request === scope.current) {
        if (message) toast(message);
        refresh();
      }
    } catch (reason) {
      if (request === scope.current) setError(reason instanceof Error ? reason.message : "操作失败，请重试");
    } finally { if (request === scope.current) setWorking(null); }
  };
  const inspect = async (file: TaskArtifact) => {
    if (!active) return;
    const request = scope.current;
    setWorking(file.path); setError("");
    try {
      const value = await inspectTaskArtifact(active, file.path);
      if (request === scope.current) setPreview(value);
    } catch (reason) {
      if (request === scope.current) setError(reason instanceof Error ? reason.message : "文件检查失败");
    } finally { if (request === scope.current) setWorking(null); }
  };
  const recover = () => {
    if (!active) return;
    if (!useConsole.getState().settings.model) {
      setOpen(false);
      toast({ msg: "先选择聊天模型，再恢复任务；检查点会保留", actionLabel: "配置模型",
        actionCb: () => useUi.getState().openSettings() });
      return;
    }
    const threadId = active;
    const request = scope.current;
    const action = () => perform("recover", async () => {
      await recoverSession(threadId);
      if (request === scope.current && useConsole.getState().active === threadId) {
        setOpen(false);
        await useConsole.getState().send("继续完成上次中断的任务。请先核对已有产物，避免重复执行已经完成的写操作。");
      }
    });
    if (view?.recovery?.has_pending_effects) {
      askConfirm("上次执行可能已写入文件或产生外部效果。继续后会先核对现状，再执行未完成部分。", () => { void action(); });
    } else { void action(); }
  };

  if (!active || !messageId) return null;
  const tools = busy ? execution.steps.filter((event) => event.tool).map((event) => ({
    name: event.tool!.name, ok: event.tool!.ok, error: event.tool!.error, result: event.output || "",
  })) : view?.tools || [];
  const failed = view?.program?.status === "failed" || tools.some((tool) => tool.ok === false) || execution.failed;
  const apps = view?.apps || [];
  const artifactCount = (view?.artifacts.length || 0) + apps.length;
  const status = pending ? "等待你的审批" : busy ? "任务执行中" : loading ? "正在读取执行记录"
    : error && !view ? "记录暂不可用"
    : view?.recovery ? "任务可恢复" : failed ? "需要处理" : stopped ? "任务已停止"
    : view?.program?.status === "invalidated" ? (view.program.fallback ? "已重新执行" : "程序已失效") : view?.program?.status === "verified" ? "结果检查通过"
    : view?.auto_program ? "已自动收录可智能复用"
    : artifactCount ? "已生成产物" : "本轮执行记录";
  const tone = pending || (!busy && (failed || view?.recovery || error)) ? "attention" : busy ? "active" : "idle";
  const returnToChat = () => {
    setOpen(false);
    requestAnimationFrame(() => document.getElementById("msgInput")?.focus());
  };

  const close = () => {
    const focusedInside = drawerRef.current?.contains(document.activeElement);
    setOpen(false);
    if (focusedInside) requestAnimationFrame(() => document.querySelector<HTMLButtonElement>(".task-panel-trigger")?.focus());
  };

  return <aside className="task-drawer" id="task-drawer" ref={drawerRef} role="complementary" aria-hidden={!open} data-open={open} aria-labelledby="task-drawer-title"
    onKeyDown={(event) => {
      if (event.key === "Escape" && !confirmMsg) { event.preventDefault(); event.stopPropagation(); close(); }
    }}>
        <header className="task-drawer-head">
          <h2 id="task-drawer-title">本轮任务</h2>
          <Button size="icon" icon={<X size={18} />} title="关闭任务面板" onClick={close} />
        </header>
        <div className="task-drawer-context"><span className={`task-state ${tone}`}><i />{status}</span><p title={task}>{task}</p></div>
        <Tabs value={tab} onChange={setTab} variant="line" options={[
          { id: "task-tools", label: "执行" },
          { id: "task-files", label: view ? `产物 ${view.artifacts.length + apps.length}` : "产物" }, { id: "task-programs", label: view ? `程序 ${programs.length}` : "程序" },
        ]} />
        <div className="task-drawer-body" role="tabpanel" id={`tab-panel-${tab}`} aria-label={{
          "task-tools": "执行记录", "task-files": "产物检查", "task-programs": "可复用程序",
        }[tab]} tabIndex={0}>
          {error && <div className="task-notice danger" role="alert"><AlertTriangle size={16} /><div><strong>操作未完成</strong><p>{error}</p><button onClick={refresh} disabled={!!working}>重新读取记录</button></div></div>}
          {loading ? <div className="task-loading" role="status" aria-label="正在读取执行记录"><Skeleton variant="card" rows={4} /><Skeleton variant="list" rows={3} /></div> : !busy && !view && error ? null : <>
            {tab === "task-tools" && <>
              {(pending || view?.recovery || stopped) && <div className="task-notice"><RotateCcw size={17} /><div>
                <strong>{pending ? "这一步需要你确认" : view?.recovery ? "从中断处继续" : "执行已停止"}</strong>
                <p>{pending ? "返回对话查看工具参数，批准或拒绝本次操作。" : view?.recovery?.summary || "已有结果会保留，可在对话中说明下一步。"}</p>
                {taskNoticeAction(pending, !!view?.recovery) === "recover" ? <Button size="sm" icon={<RotateCcw />} loading={working === "recover"} disabled={busy || !!working} onClick={recover}>恢复并继续</Button>
                  : <Button size="sm" onClick={returnToChat}>返回对话</Button>}
              </div></div>}
              {view?.program && <div className={`task-notice ${view.program.status === "failed" ? "danger" : ""}`}><Shield size={17} /><div>
                <strong>{programOutcome(view.program).title}</strong>
                <p>{view.program.reason || programOutcome(view.program).description}</p><code>{view.program.id} · v{view.program.version}</code>
              </div></div>}
              {view?.auto_program && <div className="task-notice"><Layers size={17} /><div>
                <strong>已自动收录为可智能复用程序</strong>
                <p>{view.auto_program.note}</p><code>{view.auto_program.id} · v{view.auto_program.version}</code>
              </div></div>}
              <div className="task-run-summary"><span>{busy ? nodeLabel(execution.current || "正在准备") : `${tools.length} 次工具调用`}</span><span>{duration != null ? `${duration.toFixed(1)}s` : ""}</span></div>
              {!!artifactCount && <button className="task-result-link" onClick={() => setTab("task-files")}><FileText size={15} /><span>{artifactCount} 个产物可查看</span><ChevronRight size={14} /></button>}
              <div className="task-section-heading"><div><h3>工具与结果</h3><p>展开一条调用，查看实际返回内容。</p></div>{busy && <span className="task-state active"><i />实时更新</span>}</div>
              {tools.length === 0 && <div className="task-empty"><Wrench size={28} /><strong>{busy ? "正在等待工具调用" : "本轮没有工具调用"}</strong><p>{busy ? "有新结果时会自动显示在这里。" : "纯对话无需调用工具，回复保留在对话中。"}</p></div>}
              <div className="task-tool-list">{tools.map((tool, index) => <details key={`${tool.name}-${index}`} className="task-tool" data-failed={tool.ok === false}>
                <summary><span className="task-tool-index">{String(index + 1).padStart(2, "0")}</span><Wrench size={14} /><code>{tool.name}</code><span className="task-tool-status">{tool.ok === true ? "成功" : tool.ok === false ? "失败" : "待确认"}</span><ChevronRight size={14} /></summary>
                <pre>{tool.error || tool.result || "工具已返回，详细结果请查看对话。"}</pre>
              </details>)}</div>
              {view?.query_result && <div className="task-save-card"><div><h3>查询结果结构</h3><p>结构规则由程序自动检查；实际数据是否满足业务目标仍按任务验收。</p><pre>{view.query_result.content}</pre><details><summary>查看结构检查规则</summary><pre>{JSON.stringify(view.query_result.structure, null, 2)}</pre></details></div></div>}
            </>}
            {tab === "task-files" && <>
              <div className="task-section-heading"><div><h3>实际产物</h3><p>打开预览或下载文件查看结果；可复用程序会在验收后自动收录。</p></div></div>
              {!artifactCount && <div className="task-empty"><FileText size={28} /><strong>{busy ? "产物将在执行结束后显示" : "本轮没有产物"}</strong><p>可以让智能体生成文件或交互页面，再来检查。</p><Button size="sm" onClick={returnToChat}>返回对话</Button></div>}
              {view?.artifacts.map((file) => <div className="task-file" key={file.path}>
                <span className="task-file-icon"><FileText size={19} /></span><div className="task-file-name"><strong title={file.path}>{file.name}</strong><span>{fileSize(file.size)}</span></div>
                <Button size="sm" loading={working === file.path} disabled={!!working} onClick={() => void inspect(file)}>预览</Button>
                <a className="task-icon-button" href={`/api/program?thread_id=${encodeURIComponent(active)}&download=${encodeURIComponent(file.path)}`} download aria-label={`下载 ${file.name}`} title={`下载 ${file.name}`}><Download size={15} /></a>
              </div>)}
              {apps.map((app) => <section className="task-preview" key={app.sha256} aria-label={`${app.name}预览`} tabIndex={0}>
                <header><strong>{app.name}</strong></header>
                <p>{fileSize(app.size)}</p>
                <AppRenderer html={app.html} title={app.name} />
              </section>)}
              {preview && <section className="task-preview" aria-label="文件内容预览" ref={previewRef} tabIndex={-1}>
                <header><strong>{preview.path.split(/[\\/]/).pop()}</strong><Button size="icon" icon={<X size={15} />} title="关闭文件预览" onClick={() => setPreview(null)} /></header>
                <p className="task-preview-path">{preview.path}</p>
                {preview.binary ? <p>此文件无法显示文本预览，请下载后查看。</p> : <pre>{preview.content || "（空文件）"}</pre>}
                {preview.truncated && <p>预览显示部分内容，请下载查看完整文件。</p>}
              </section>}
            </>}
            {tab === "task-programs" && <>
              <div className="task-section-heading">
                <div>
                  <h3>自动复用程序</h3>
                  <p>任务完成后自动沉淀并提取参数，后续同类需求由智能体全自动判断是否复用，无需手动配置。</p>
                </div>
                <Layers size={19} />
              </div>
              {allPrograms.length > 0 && (
                <div style={{ display: "flex", gap: 6, marginBottom: 10 }}>
                  <Button size="sm" variant={programScope === "session" ? "primary" : "ghost"} onClick={() => setProgramScope("session")}>
                    本会话 ({programs.length})
                  </Button>
                  <Button size="sm" variant={programScope === "all" ? "primary" : "ghost"} onClick={() => setProgramScope("all")}>
                    全部已沉淀 ({allPrograms.length})
                  </Button>
                </div>
              )}
              {visiblePrograms.length === 0 && <div className="task-empty"><Layers size={28} /><strong>{programScope === "all" ? "还没有已沉淀的程序" : "当前会话还没有沉淀程序"}</strong><p>{allPrograms.length > 0 && programScope === "session" ? "可切换到「全部已沉淀」查看智能体已自动学会的流程。" : "正常对话完成带工具产物的任务后，智能体会自动沉淀并在后续同类任务中自主复用。"}</p></div>}
              {visiblePrograms.map((program) => {
                const autoActive = program.routed || !!program.automatic_candidate;
                return (
                <article className="task-program" key={program.id}>
                  <header><span className="task-program-icon"><Layers size={18} /></span><span className="task-state"><i />{autoActive ? "自动复用中" : "已停用"}</span><small>v{program.version}</small></header>
                  <h3>{program.capability || program.task_description || program.id}</h3><code>{program.id}</code>
                  <p>{program.invalid_reason || (program.input_schema?.type ? "智能传参 · 智能体遇到同类需求时会自动判断并填入新参数复用" : "自动复用 · 智能体遇到同类任务时会自动判断复用")}</p>
                  {program.outputs.length > 0 && <p>产出：{program.outputs.join("、")}</p>}
                  {program.side_effects.length > 0 && <p>副作用工具：{program.side_effects.join("、")}</p>}
                  <p>{program.feedback.business.sample_sufficient
                    ? `业务验收通过率 ${Math.round((program.feedback.business.success_rate ?? 0) * 100)}%（${program.feedback.business.verified}/${program.feedback.business.runs}）`
                    : `复用记录 ${program.feedback.business.runs} 次`}</p>
                  <footer>
                    {autoActive && (
                      <Button size="sm" disabled={!!working || busy} loading={working === program.id} onClick={() => void perform(program.id, () => programPost({ action: "set_enabled", program_id: program.id, enabled: false }), "已停用该程序的自动复用")}>停用</Button>
                    )}
                    <Button size="icon" icon={<Trash2 size={14} />} title={`删除程序 ${program.id}`} disabled={!!working || busy} onClick={() => askConfirm("删除此程序？已生成的文件和会话记录会保留，仅移除自动复用沉淀。", () => { void perform(program.id, () => programPost({ action: "delete", program_id: program.id }), "程序已删除"); })} />
                  </footer>
                </article>
                );
              })}
            </>}
          </>}
        </div>
        <footer className="task-drawer-foot"><span>{busy ? <><span className="execution-pulse" />执行进度自动更新</> : <><Shield size={13} />文件检查与执行记录</>}</span><button disabled={loading || busy || !!working} onClick={refresh} aria-label="刷新任务记录"><RefreshCw size={13} />刷新</button></footer>
  </aside>;
});

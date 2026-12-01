import { memo, useEffect, useMemo, useRef, useState } from "react";
import { shallow } from "zustand/shallow";
import { useConsole } from "../../store/console";
import { useTrace } from "../../store/trace";
import { askConfirm, toast, useUi } from "../../store/ui";
import {
  fetchTaskExecution, inspectTaskArtifact, recoverSession, saveTaskProgram,
  programPost, type TaskExecution, type TaskArtifact,
} from "../../lib/api";
import { currentExecution, executionContext, programOutcome, taskNoticeAction } from "../../lib/execution";
import { Button, Skeleton, Tabs } from "../ui";
import {
  AlertTriangle, Check, ChevronRight, Download, FileText,
  Layers, Play, RefreshCw, RotateCcw, Save, Shield, Trash2, Wrench, X,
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
  const events = useTrace((state) => open && busy ? state.events : EMPTY_EVENTS);
  const setOpen = useUi((state) => state.setExecutionOpen);
  const confirmMsg = useUi((state) => state.confirmMsg);
  const [tab, setTab] = useState<PanelTab>("task-tools");
  const [data, setData] = useState<{ session: TaskExecution; programs: ProgramSummary[] } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [working, setWorking] = useState<string | null>(null);
  const [checked, setChecked] = useState<Record<string, string>>({});
  const [checkedQuery, setCheckedQuery] = useState("");
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof inspectTaskArtifact>> | null>(null);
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
  useEffect(() => { setTab("task-tools"); }, [active]);
  useEffect(() => () => setOpen(false), [setOpen]);
  useEffect(() => {
    scope.current += 1;
    loaded.current = ""; inflight.current = "";
    setChecked({}); setCheckedQuery(""); setPreview(null);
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
      setCheckedQuery((current) => current === value.session.query_result?.sha256 ? current : "");
      setChecked((current) => Object.fromEntries(Object.entries(current).filter(([path, hash]) =>
        value.session.artifacts.some((file) => file.path === path && file.sha256 === hash))));
    }).catch((reason) => { if (request === scope.current) setError(reason.message || "执行记录暂时无法读取"); })
      .finally(() => { if (request === scope.current) { inflight.current = ""; setLoading(false); } });
  }, [active, busy, messageId, open, reload]);

  const view = !busy && loaded.current === `${active}:${messageId}:${reload}`
    && data?.session.thread_id === active ? data.session : null;
  const programs = data?.session.thread_id === active ? data.programs.filter((program) => program.source_thread === active) : [];
  const refresh = () => setReload((value) => value + 1);
  const perform = async (key: string, action: () => Promise<unknown>, message?: string) => {
    const request = scope.current;
    setWorking(key); setError("");
    try {
      await action();
      if (request === scope.current) {
        if (message) toast(message);
        if (key === "save") setTab("task-programs");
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
  const checkedCount = Object.keys(checked).length;
  const status = pending ? "等待你的审批" : busy ? "任务执行中" : loading ? "正在读取执行记录"
    : error && !view ? "记录暂不可用"
    : view?.recovery ? "任务可恢复" : failed ? "需要处理" : stopped ? "任务已停止"
    : view?.program?.status === "invalidated" ? (view.program.fallback ? "已重新执行" : "程序已失效") : view?.program?.status === "verified" ? "结果检查通过"
    : checkedCount ? `已确认 ${checkedCount}/${view?.artifacts.length || 0} 个产物` : view?.artifacts.length ? "产物待检查" : "本轮执行记录";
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
      if (event.key === "Escape" && !confirmMsg) { event.stopPropagation(); close(); }
    }}>
        <header className="task-drawer-head">
          <h2 id="task-drawer-title">本轮任务</h2>
          <Button size="icon" icon={<X size={18} />} title="关闭任务面板" onClick={close} />
        </header>
        <div className="task-drawer-context"><span className={`task-state ${tone}`}><i />{status}</span><p title={task}>{task}</p></div>
        <Tabs value={tab} onChange={setTab} variant="line" options={[
          { id: "task-tools", label: "执行" },
          { id: "task-files", label: view ? `产物 ${view.artifacts.length}` : "产物" }, { id: "task-programs", label: view ? `程序 ${programs.length}` : "程序" },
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
              <div className="task-run-summary"><span>{busy ? nodeLabel(execution.current || "正在准备") : `${tools.length} 次工具调用`}</span><span>{duration != null ? `${duration.toFixed(1)}s` : ""}</span></div>
              {!!view?.artifacts.length && <button className="task-result-link" onClick={() => setTab("task-files")}><FileText size={15} /><span>{view.artifacts.length} 个文件可查看</span><ChevronRight size={14} /></button>}
              <div className="task-section-heading"><div><h3>工具与结果</h3><p>展开一条调用，查看实际返回内容。</p></div>{busy && <span className="task-state active"><i />实时更新</span>}</div>
              {tools.length === 0 && <div className="task-empty"><Wrench size={28} /><strong>{busy ? "正在等待工具调用" : "本轮没有工具调用"}</strong><p>{busy ? "有新结果时会自动显示在这里。" : "纯对话无需调用工具，回复保留在对话中。"}</p></div>}
              <div className="task-tool-list">{tools.map((tool, index) => <details key={`${tool.name}-${index}`} className="task-tool" data-failed={tool.ok === false}>
                <summary><span className="task-tool-index">{String(index + 1).padStart(2, "0")}</span><Wrench size={14} /><code>{tool.name}</code><span className="task-tool-status">{tool.ok === true ? "成功" : tool.ok === false ? "失败" : "待确认"}</span><ChevronRight size={14} /></summary>
                <pre>{tool.error || tool.result || "工具已返回，详细结果请查看对话。"}</pre>
              </details>)}</div>
              {view?.query_result && <div className="task-save-card"><div><h3>检查查询结果</h3><p>再次执行时会重新查询，并检查 JSON 结构；数据内容仍需根据任务判断。</p><pre>{view.query_result.content}</pre><details><summary>查看结构检查规则</summary><pre>{JSON.stringify(view.query_result.structure, null, 2)}</pre></details></div>
                <Button size="sm" icon={<Check size={14} />} disabled={!!working} onClick={() => setCheckedQuery(view.query_result!.sha256)}>{checkedQuery === view.query_result.sha256 ? "已检查结果" : "确认已检查结果"}</Button>
                <Button variant="primary" size="sm" icon={<Save size={14} />} loading={working === "save"} disabled={busy || !!working || !view.can_save || checkedQuery !== view.query_result.sha256} onClick={() => void perform("save", () => saveTaskProgram(active, {}, checkedQuery), "查询流程已保存，可在「程序」中再次执行。")} >保存查询流程</Button></div>}
            </>}
            {tab === "task-files" && <>
              <div className="task-section-heading"><div><h3>检查实际产物</h3><p>打开预览或下载文件，确认后再保存执行步骤。</p></div><span className="task-count">{checkedCount} 已确认</span></div>
              {!view?.artifacts.length && <div className="task-empty"><FileText size={28} /><strong>{busy ? "产物将在执行结束后显示" : "本轮没有文件产物"}</strong><p>可以让智能体生成报告、代码或其他文件，再来检查。</p><Button size="sm" onClick={returnToChat}>返回对话</Button></div>}
              {view?.artifacts.map((file) => <div className="task-file" key={file.path} data-checked={!!checked[file.path]}>
                <span className="task-file-icon"><FileText size={19} /></span><div className="task-file-name"><strong title={file.path}>{file.name}</strong><span>{fileSize(file.size)} · {checked[file.path] ? "已确认符合预期" : "尚未检查"}</span></div>
                <Button size="sm" loading={working === file.path} disabled={!!working} onClick={() => void inspect(file)}>{checked[file.path] ? "再次查看" : "检查"}</Button>
                <a className="task-icon-button" href={`/api/program?thread_id=${encodeURIComponent(active)}&download=${encodeURIComponent(file.path)}`} download aria-label={`下载 ${file.name}`} title={`下载 ${file.name}`}><Download size={15} /></a>
              </div>)}
              {preview && <section className="task-preview" aria-label="文件内容预览" ref={previewRef} tabIndex={-1}>
                <header><strong>{preview.path.split(/[\\/]/).pop()}</strong><Button size="icon" icon={<X size={15} />} title="关闭文件预览" onClick={() => setPreview(null)} /></header>
                <p className="task-preview-path">{preview.path}</p>
                {preview.binary ? <p>此文件无法显示文本预览。请下载并打开，核对内容后再确认。</p> : <pre>{preview.content || "（空文件）"}</pre>}
                {preview.truncated && <p>预览显示部分内容，请下载查看完整文件。</p>}
                <Button variant="primary" size="sm" icon={<Check size={14} />} onClick={() => { setChecked((value) => ({ ...value, [preview.path]: preview.sha256 })); setPreview(null); }}>确认产物符合预期</Button>
              </section>}
              {!!view?.artifacts.length && <div className="task-save-card"><div><h3>保存本次执行</h3><p>{view.reason || (checkedCount ? `已确认 ${checkedCount} 个产物，后续按此检查结果。` : "先检查至少一个文件，确认后即可保存。")}</p>{!!view.detected_tests?.length && <p>已识别测试：{view.detected_tests.join("；")}。保存、再次执行和重新启用时会运行这些测试，请确认其副作用。</p>}</div>
                <Button variant="primary" size="md" icon={<Save size={15} />} loading={working === "save"} disabled={busy || !!working || !view.can_save || !checkedCount}
                  onClick={() => void perform("save", () => saveTaskProgram(active, checked), "程序已保存，可在「程序」中再次执行。")}>保存为可复用程序</Button>
                {programs.length > 0 && <button className="task-text-button" onClick={() => setTab("task-programs")}>查看本会话的程序 <ChevronRight size={13} /></button>}
              </div>}
            </>}
            {tab === "task-programs" && <>
              <div className="task-section-heading"><div><h3>可复用程序</h3><p>保存可靠步骤，由智能体按任务选择复用。</p></div><Layers size={19} /></div>
              {programs.length === 0 && <div className="task-empty"><Layers size={28} /><strong>还没有保存过程序</strong><p>完成一次任务，检查产物后，就能把它保存下来。</p><Button size="sm" onClick={() => setTab("task-files")}>去检查产物 <ChevronRight size={13} /></Button></div>}
              {programs.map((program) => <article className="task-program" key={program.id}>
                <header><span className="task-program-icon"><Layers size={18} /></span><span className="task-state"><i />{program.routed ? "可复用" : "已停用"}</span><small>v{program.version}</small></header>
                <h3>{program.capability || program.task_description || program.id}</h3><code>{program.id}</code>
                <p>{program.invalid_reason || (program.routed ? (program.input_schema?.type ? "可传参 · 按本次需求查询并检查新结果" : "固定步骤 · 相同任务与输入可复用") : "重新验收通过后才会恢复自动复用。")}</p>
                {program.outputs.length > 0 && <p>产出：{program.outputs.join("、")}</p>}
                {program.preconditions.length > 0 && <p>前置：{program.preconditions.join("、")}</p>}
                {program.side_effects.length > 0 && <p>副作用工具：{program.side_effects.join("、")}</p>}
                <p>{program.feedback.business.sample_sufficient
                  ? `业务验收通过率 ${Math.round((program.feedback.business.success_rate ?? 0) * 100)}%（${program.feedback.business.verified}/${program.feedback.business.runs}）`
                  : `业务验收反馈样本不足（${program.feedback.business.runs}/5）`}</p>
                {program.feedback.structure.runs > 0 && <p>{program.feedback.structure.sample_sufficient
                  ? `结构可用率 ${Math.round((program.feedback.structure.success_rate ?? 0) * 100)}%（不代表业务正确）`
                  : `结构验收样本 ${program.feedback.structure.runs}/5（不代表业务正确）`}</p>}
                <footer><Button size="sm" variant="primary" icon={<Play size={13} />} disabled={busy || !!working || !program.routed} onClick={() => { setOpen(false); void useConsole.getState().send(program.task_description); }}>再次执行</Button>
                  <Button size="sm" disabled={!!working || busy} loading={working === program.id} onClick={() => void perform(program.id, () => programPost({ action: "set_enabled", program_id: program.id, enabled: !program.routed }), program.routed ? "程序已停用" : "程序已通过验收并启用")}>{program.routed ? "停用" : "重新验收"}</Button>
                  <Button size="icon" icon={<Trash2 size={14} />} title={`删除程序 ${program.id}`} disabled={!!working || busy} onClick={() => askConfirm("删除此可复用程序？已生成的文件和会话记录会保留，程序定义将被移除。", () => { void perform(program.id, () => programPost({ action: "delete", program_id: program.id }), "程序已删除"); })} />
                </footer>
              </article>)}
            </>}
          </>}
        </div>
        <footer className="task-drawer-foot"><span>{busy ? <><span className="execution-pulse" />执行进度自动更新</> : <><Shield size={13} />文件检查与执行记录</>}</span><button disabled={loading || busy || !!working} onClick={refresh} aria-label="刷新任务记录"><RefreshCw size={13} />刷新</button></footer>
  </aside>;
});

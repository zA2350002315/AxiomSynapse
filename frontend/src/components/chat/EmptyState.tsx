import { useEffect, useRef, useState } from "react";
import { useConsole } from "../../store/console";
import { toast, useUi } from "../../store/ui";
import { XiaoE } from "../XiaoE";
import { ModelSelector } from "../input/ModelSelector";
import { ContextSettings } from "../input/ContextSettings";
import { fetchModelsConfig, fetchSettings, saveDefaultModel } from "../../lib/api";
import type { ModelsConfig } from "../../types";
import { ArrowUp, Brain, Code, FolderOpen, Layers, MessageSquare, Sparkles } from "../../lib/icons";
import { useConnectionStatus } from "../../hooks/useConnectionStatus";
import { stageTaskRequest,startTaskRequest } from "../../lib/taskConversation";

const QUICK_STARTS = [
  { icon: Code, title: "分析项目", description: "读懂结构，发现改进空间", mode: "code" as const,
    prompt: "请分析当前工作目录的项目，梳理目录结构、技术栈、启动方式和主要业务流程，并给出改进建议。" },
  { icon: Layers, title: "构建功能", description: "让一个想法真正运行起来", mode: "code" as const,
    prompt: "我想在当前项目中新增一个功能：\n\n请先理解项目结构，再给出实现方案。" },
  { icon: MessageSquare, title: "一起想想", description: "探索思路，找到下一步", mode: "ask" as const,
    prompt: "我想和你一起讨论一个想法：\n\n请帮我梳理目标、可选方案和下一步。" },
];

/* 空状态：Codex 风格居中任务编排器（大输入框 + 模型/目录胶囊 + 对话/执行切换） */
export function EmptyState() {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<"ask" | "code">("code");
  const taskMode=useUi(s=>s.tasksOpen);
  const taskAdvanced=useUi(s=>s.taskAdvanced);
  const [taskSending,setTaskSending]=useState(false);
  const taskSendingRef=useRef(false);
  const workdir = useUi((s) => s.workdir);
  const [mOpen, setMOpen] = useState(false);
  const [mCfg, setMCfg] = useState<ModelsConfig | null>(null);
  const [mLoading, setMLoading] = useState(false);
  const [mError, setMError] = useState("");
  const send = useConsole((s) => s.send);
  const setModel = useConsole((s) => s.setModel);
  const modelLabel = useConsole((s) => s.modelLabel);
  const settingsModel = useConsole((s) => s.settings.model);
  const openDirPicker = useUi((s) => s.openDirPicker);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const { isConnected } = useConnectionStatus();

  useEffect(() => {
    void fetchSettings().catch(() => {});
  }, []);

  const loadModels = () => {
    setMLoading(true); setMError("");
    fetchModelsConfig().then(setMCfg)
      .catch((reason) => setMError(reason instanceof Error ? reason.message : "请检查服务连接后重试"))
      .finally(() => setMLoading(false));
  };
  const openModels = () => {
    if (!mOpen) loadModels();
    setMOpen(!mOpen);
  };

  const chatModels = (() => {
    if (!mCfg) return [];
    return Object.entries(mCfg.providers).flatMap(([pid, p]) =>
      mCfg.models
        .filter((m) => m.provider === pid && (m.purpose || "chat") !== "image")
        .map((m) => ({ id: m.id, label: m.label || m.model, conn: p.name || pid })),
    );
  })();

  const pickModel = async (m: { id: string; label: string }) => {
    try {
      await saveDefaultModel(m.id);
    } catch {
      toast("已切换本会话模型，但保存默认配置失败");
    }
    setModel(m.id, m.label);
    setMOpen(false);
  };

  const autoSize = () => {
    const el = taRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 260) + "px";
  };

  const submit = async () => {
    const t = text.trim();
    if (!t) return;
    if (!isConnected) { toast("工作空间尚未连接，任务内容已保留"); return; }
    if (!settingsModel) { useUi.getState().openSettings(); toast("先配置并选择聊天模型，任务内容已保留"); return; }
    if(taskMode){
      if(taskSendingRef.current)return;
      taskSendingRef.current=true;setTaskSending(true);
      try{if(taskAdvanced)stageTaskRequest(t);else await startTaskRequest(t);setText('');}
      catch(reason){toast(reason instanceof Error?reason.message:String(reason));}
      finally{taskSendingRef.current=false;setTaskSending(false);}
      return;
    }
    setText("");
    if (taRef.current) taRef.current.style.height = "auto";
    await send(t, mode);
  };

  return (
    <div className="hello">
      <div className="workspace-kicker"><span className="workspace-status-dot" />YOUR NEXT WORKSPACE</div>
      <div className="hello-mascot">
        <span className="mascot-orbit" aria-hidden="true" />
        <span className="mascot-orbit mascot-orbit-secondary" aria-hidden="true" />
        <XiaoE state="idle" size={72} />
        <span className="mascot-spark" aria-hidden="true"><Sparkles size={14} /></span>
      </div>
      <h1 className="hello-title">每个想法，<span>都有下一步。</span></h1>
      <p className="hello-description">从一个问题开始，让小 E 帮你把想法变成现实。</p>
      <div className="task-composer">
        <div className="composer-caption"><span><Sparkles size={13} /> 开始创造</span><span>YOUR SPACE TO BUILD</span></div>
        <textarea
          ref={taRef}
          disabled={taskSending}
          className="task-input"
          aria-label="描述你的任务"
          placeholder="有什么想一起完成的？"
          value={text}
          onChange={(e) => { setText(e.target.value); autoSize(); }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void submit();
            }
          }}
        />
        <div className="task-composer-foot">
          <ModelSelector
            currentLabel={modelLabel || settingsModel}
            model={settingsModel}
            open={mOpen}
            chatModels={chatModels}
            loading={mLoading}
            error={mError}
            onToggle={openModels}
            onReload={loadModels}
            onPick={(m) => { void pickModel(m); }}
          />
          <ContextSettings key={settingsModel} model={settingsModel} />
          <button className="task-capsule" title={`选择工作目录：${workdir || "默认 workspace"}`} onClick={openDirPicker}>
            <FolderOpen size={13} /><b>{workdir ? workdir.replace(/\\/g, "/").split("/").filter(Boolean).pop() : "工作目录"}</b>
          </button>
          <span className="task-spacer" />
          <span className="task-seg">
            <button aria-pressed={!taskMode && mode === "ask"} className={!taskMode && mode === "ask" ? "on" : ""} onClick={() => {setMode("ask");useUi.setState({tasksOpen:false});}}>对话</button>
            <button aria-pressed={!taskMode && mode === "code"} className={!taskMode && mode === "code" ? "on" : ""} onClick={() => {setMode("code");useUi.setState({tasksOpen:false});}}>执行</button>
            <button aria-pressed={taskMode} className={taskMode?'on':''} title="任务模式" onClick={()=>useUi.setState({tasksOpen:!taskMode})}>任务</button>
            {taskMode && <button aria-pressed={taskAdvanced} className={taskAdvanced?'on':''} disabled={taskSending} onClick={()=>useUi.setState({taskAdvanced:!taskAdvanced})}>高级设置</button>}
          </span>
          <button className="task-send" aria-label={mode === "ask" ? "发送对话" : "开始执行任务"} disabled={!text.trim() || taskSending} onClick={() => void submit()}>
            <ArrowUp size={18} />
          </button>
        </div>
      </div>
      <div className="composer-help"><span><kbd>Enter</kbd> 发送 · <kbd>Shift + Enter</kbd> 换行</span><span className={isConnected ? "workspace-online" : "workspace-offline"}><i />{isConnected ? "工作空间已连接" : "等待服务连接"}</span></div>
      {!settingsModel && <div className="workspace-setup"><Brain size={16} /><span>连接一个聊天模型，开始你的第一个任务。</span><button onClick={() => useUi.getState().openSettings()}>配置模型 <ArrowUp size={13} /></button></div>}
      <div className="quick-starts" aria-label="快捷任务">
        {QUICK_STARTS.map(({ icon: Icon, title, description, mode: nextMode, prompt }) => (
          <button className="quick-start" key={title} onClick={() => {
            setText(prompt);
            setMode(nextMode);
            requestAnimationFrame(() => { autoSize(); taRef.current?.focus(); });
          }}>
            <span className="quick-start-icon"><Icon size={18} /></span>
            <strong>{title}</strong><small>{description}</small><ArrowUp size={15} className="quick-start-arrow" />
          </button>
        ))}
      </div>
      <div className="workspace-footnote">一点灵感，无限可能。<span>POWERED BY AXIOM SYNAPSE</span></div>
    </div>
  );
}

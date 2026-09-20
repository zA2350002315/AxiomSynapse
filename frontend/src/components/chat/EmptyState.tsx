import { useEffect, useRef, useState } from "react";
import { useConsole } from "../../store/console";
import { useUi } from "../../store/ui";
import { XiaoE } from "../XiaoE";
import { ModelSelector } from "../input/ModelSelector";
import { fetchModelsConfig, saveDefaultModel } from "../../lib/api";
import type { ModelsConfig } from "../../types";

/* 空状态：Codex 风格居中任务编排器（大输入框 + 模型/目录胶囊 + 对话/执行切换） */
export function EmptyState() {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<"ask" | "code">("code");
  const [workdir, setWorkdir] = useState("");
  const [mOpen, setMOpen] = useState(false);
  const [mCfg, setMCfg] = useState<ModelsConfig | null>(null);
  const send = useConsole((s) => s.send);
  const modelLabel = useConsole((s) => s.modelLabel);
  const settingsModel = useConsole((s) => s.settings.model);
  const openDirPicker = useUi((s) => s.openDirPicker);
  const taRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    let alive = true;
    fetch("/api/settings")
      .then((r) => r.json())
      .then((j) => {
        if (!alive) return;
        const d = j.data ?? j;
        setWorkdir(d?.workdir || "默认 workspace");
      })
      .catch(() => alive && setWorkdir("默认 workspace"));
    return () => { alive = false; };
  }, []);

  const openModels = () => {
    if (!mOpen) {
      fetchModelsConfig()
        .then(setMCfg)
        .catch(() => setMCfg({ providers: {}, models: [] }));
    }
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
    await saveDefaultModel(m.id);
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
    setText("");
    if (taRef.current) taRef.current.style.height = "auto";
    await send(t, mode);
  };

  return (
    <div className="hello">
      <div className="hello-mascot"><XiaoE state="idle" size={84} /></div>
      <div className="hello-title">接下来做什么？</div>
      <div className="task-composer">
        <textarea
          ref={taRef}
          className="task-input"
          placeholder="描述任务，Enter 发送 · Shift+Enter 换行"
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
            onToggle={openModels}
            onPick={(m) => { void pickModel(m); }}
          />
          <button className="task-capsule" title="点击选择工作目录" onClick={openDirPicker}>
            目录 <b>{workdir}</b>
          </button>
          <span className="task-spacer" />
          <span className="task-seg">
            <button className={mode === "ask" ? "on" : ""} onClick={() => setMode("ask")}>对话</button>
            <button className={mode === "code" ? "on" : ""} onClick={() => setMode("code")}>执行</button>
          </span>
          <button className="task-send" disabled={!text.trim()} onClick={() => void submit()}>
            {mode === "ask" ? "Ask" : "Code"}
          </button>
        </div>
      </div>

      {/* 示例任务卡片 */}
      <div className="hello-examples">
        {EXAMPLES.map((ex) => (
          <button key={ex.title} className="hello-example-card" onClick={() => { setText(ex.prompt); taRef.current?.focus(); }}>
            <span className="hello-example-icon">{ex.icon}</span>
            <span className="hello-example-title">{ex.title}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

const EXAMPLES = [
  { icon: "🔍", title: "分析代码仓库", prompt: "帮我分析这个项目的代码结构，找出潜在问题和改进建议" },
  { icon: "📝", title: "写个脚本", prompt: "写一个 Python 脚本，批量重命名当前目录下的图片文件" },
  { icon: "🌐", title: "调研技术方案", prompt: "调研一下当前主流的 RAG 框架对比，给出选型建议" },
  { icon: "🎨", title: "生成网页", prompt: "做一个简洁的个人主页，深色风格，带动画效果" },
];

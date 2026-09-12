import { useEffect, useRef, useState } from "react";
import { useConsole } from "../../store/console";
import { XiaoE } from "../XiaoE";

const SUGGESTIONS: { icon: string; text: string }[] = [
  { icon: "⌨", text: "用 Python 写一个批量重命名文件的脚本，并加异常处理" },
  { icon: "🔎", text: "联网查一下今天的 AI 新闻，总结成 3 条要点" },
  { icon: "📁", text: "分析当前工作目录，说明这个项目的结构与入口" },
  { icon: "🧹", text: "扫描 C 盘可清理的临时文件，先给方案再执行" },
];

/* 空状态：Codex 风格居中任务编排器（大输入框 + 模型/目录胶囊 + 对话/执行切换） */
export function EmptyState() {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<"ask" | "code">("code");
  const [workdir, setWorkdir] = useState("");
  const send = useConsole((s) => s.send);
  const modelLabel = useConsole((s) => s.modelLabel);
  const settingsModel = useConsole((s) => s.settings.model);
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
          <span className="task-capsule" title="当前模型">
            模型 <b>{modelLabel || settingsModel}</b>
          </span>
          <span className="task-capsule" title="工作目录">
            目录 <b>{workdir}</b>
          </span>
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
      <div className="hello-suggest">
        {SUGGESTIONS.map((s) => (
          <button
            key={s.text}
            type="button"
            className="hello-sug"
            onClick={() => {
              setText(s.text);
              taRef.current?.focus();
              setTimeout(autoSize, 0);
            }}
            title={s.text}
          >
            <span className="hello-sug-ic">{s.icon}</span>
            {s.text}
          </button>
        ))}
      </div>
    </div>
  );
}

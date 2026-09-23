import { useEffect, useRef, useState } from "react";
import type { WorkerDef } from "../types";
import { saveWorker } from "../lib/api";
import { toast } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";

/* ================= 子 Agent 表单（居中弹窗） ================= */
export default function WorkerModal({
  worker,
  availableTools,
  onClose,
}: {
  worker: WorkerDef | null;
  availableTools: { name: string; desc: string }[];
  onClose: () => void;
}) {
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [model, setModel] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [tools, setTools] = useState<string[]>([]);
  const boxRef = useRef<HTMLDivElement>(null);
  useFocusTrap(boxRef, !!worker);

  // Esc 关闭子 Agent 弹窗
  useEffect(() => {
    if (!worker) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [worker, onClose]);

  useEffect(() => {
    if (worker) {
      setId(worker.id);
      setName(worker.name);
      setPrompt(worker.prompt);
      setModel(worker.model || "");
      setEnabled(worker.enabled !== false);
      setTools(worker.tools || []);
    } else {
      setId("");
      setName("");
      setPrompt("");
      setModel("");
      setEnabled(true);
      setTools([]);
    }
  }, [worker]);

  const toggleTool = (t: string) =>
    setTools((v) => (v.includes(t) ? v.filter((x) => x !== t) : [...v, t]));

  const save = async () => {
    if (!id.trim() || !name.trim()) {
      toast("请填写 ID 和名称");
      return;
    }
    try {
      await saveWorker({
        id: id.trim(),
        name: name.trim(),
        prompt,
        model: model || undefined,
        enabled,
        tools,
      });
      toast("已保存子 Agent");
      onClose();
    } catch (e) {
      toast("保存失败：" + (e instanceof Error ? e.message : e));
    }
  };

  return (
    <div className="modal-mask center show">
      <div className="modal-lg" ref={boxRef} role="dialog" aria-modal="true" aria-label={worker ? "编辑子 Agent" : "新建子 Agent"} style={{ height: "auto", maxHeight: "82vh" }}>
        <div className="modal-head">
          <h2>
            <span className="ic">🤖</span> {worker ? "编辑子 Agent" : "新建子 Agent"}
          </h2>
          <button className="modal-x" onClick={onClose}>
            ✕
          </button>
        </div>
        <div className="set-pane">
          <div className="set-row">
            <label>ID（唯一标识）</label>
            <input className="inp" value={id} disabled={!!worker} onChange={(e) => setId(e.target.value)} placeholder="如 research_agent" />
          </div>
          <div className="set-row">
            <label>名称</label>
            <input className="inp" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="set-row">
            <label>系统提示词</label>
            <textarea className="inp" rows={5} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
          </div>
          <div className="set-row">
            <label>模型（可选，留空继承主模型）</label>
            <input className="inp" value={model} onChange={(e) => setModel(e.target.value)} placeholder="留空 = 用 models.json 的 default_model；或填带前缀的完整 id，如 deepseek/deepseek-v4-flash" />
          </div>
          <div className="set-row">
            <label>可用工具（点击切换）</label>
            <div>
              {availableTools.map((t) => (
                <span
                  key={t.name}
                  className={"grp-chip" + (tools.includes(t.name) ? " on" : "")}
                  title={t.desc}
                  onClick={() => toggleTool(t.name)}
                >
                  {t.name}
                </span>
              ))}
              {availableTools.length === 0 && <span className="set-hint">（无可用工具）</span>}
            </div>
          </div>
          <div className="set-row" style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span>启用</span>
            <button className={"switch" + (enabled ? " on" : "")} onClick={() => setEnabled((v) => !v)} />
          </div>
        </div>
        <div className="modal-foot">
          <span className="foot-hint" />
          <button className="modal-close" onClick={save}>
            保存
          </button>
        </div>
      </div>
    </div>
  );
}

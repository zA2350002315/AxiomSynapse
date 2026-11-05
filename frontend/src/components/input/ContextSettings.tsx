import { useEffect, useId, useRef, useState } from "react";
import { fetchModelsConfig, saveModelContext } from "../../lib/api";
import { Settings, X } from "../../lib/icons";
import { toast } from "../../store/ui";
import type { CustomModelDef, ModelsConfig } from "../../types";

const CONTEXT_PRESETS = [
  { label: "短", tokens: 256000 },
  { label: "中", tokens: 512000 },
  { label: "长", tokens: null },
] as const;

function selectedPreset(model: CustomModelDef) {
  if (!model.detected_context_window) return null;
  if (model.context_window == null) return CONTEXT_PRESETS[2];
  return CONTEXT_PRESETS.find((item) => (item.tokens ?? model.detected_context_window) === model.context_window) ?? null;
}

export function ContextSettings({ model }: { model: string }) {
  const [open, setOpen] = useState(false);
  const [cfg, setCfg] = useState<ModelsConfig | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const ref = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const entry = cfg?.models.find((item) => item.id === model);

  useEffect(() => {
    if (!model) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    fetchModelsConfig().then((data) => { if (!cancelled) setCfg(data); })
      .catch((reason) => { if (!cancelled) setError((reason as Error)?.message || "读取失败"); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [model, refresh]);

  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  const close = () => { setOpen(false); triggerRef.current?.focus(); };
  return <div className="context-settings" ref={ref} onBlur={(event) => {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }} onKeyDown={(event) => {
    if (open && event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); }
  }}>
    <button className="context-trigger" type="button" ref={triggerRef} disabled={!model}
      aria-label="上下文设置" aria-haspopup="dialog" aria-expanded={open}
      aria-controls={open ? titleId + "-panel" : undefined}
      title={model ? "配置当前模型的上下文窗口与整理比例" : "请先选择模型"}
      onClick={() => { if (!open) setRefresh((value) => value + 1); setOpen(!open); }}>
      <Settings size={13} /><span>上下文</span>
      {entry && <small>{selectedPreset(entry)?.label ?? (entry.context_window == null ? "自动" : "自定义")}</small>}
    </button>
    {open && <div className="context-popover" id={titleId + "-panel"} role="dialog" aria-modal="false" aria-labelledby={titleId}>
      <div className="context-popover-head"><strong id={titleId}>上下文设置</strong>
        <button className="context-close" type="button" aria-label="关闭上下文设置" onClick={close}><X size={14} /></button></div>
      <p className="context-model-name">{entry?.label || entry?.model || model}</p>
      {loading ? <p className="context-description" role="status">正在读取模型设置…</p>
        : error ? <div role="alert"><p className="context-error">{error}</p><button className="mini-btn" onClick={() => setRefresh((value) => value + 1)}>重新加载</button></div>
        : entry ? <>
          <div className="context-budget"><span>当前窗口</span><strong>{(entry.context_window ?? entry.detected_context_window)?.toLocaleString() ?? "未识别"} token</strong></div>
          <ModelContextForm model={entry} disabled={cfg?.allow_edit === false} onSaved={(updated) => { setCfg(updated); close(); }} />
        </> : <p className="context-description" role="alert">当前模型已移除，请重新选择模型。</p>}
    </div>}
  </div>;
}

export function ModelContextForm({ model, onSaved, disabled }: {
  model: CustomModelDef; onSaved: (cfg: ModelsConfig) => void; disabled: boolean;
}) {
  const [window, setWindow] = useState(model.context_window?.toString() ?? "");
  const [ratio, setRatio] = useState(String(Number(((model.context_ratio ?? 0.9) * 100).toFixed(2))));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const selectPreset = async (tokens: number | null) => {
    if (!model.detected_context_window || model.detected_context_window < 256000 ||
        (tokens != null && tokens > model.detected_context_window)) return;
    setSaving(true);
    setError("");
    try {
      onSaved(await saveModelContext(model.id, tokens, model.context_ratio ?? null));
      toast(`已更新「${model.label || model.model || model.id}」的上下文，下次模型调用生效`);
    } catch (e) {
      setError((e as Error)?.message || "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const save = async (reset = false) => {
    const tokens = window.trim() ? Number(window) : null;
    const fraction = Number(ratio) / 100;
    if (!reset && ((tokens !== null && (!Number.isSafeInteger(tokens) || tokens <= 0)) ||
      !Number.isFinite(fraction) || fraction <= 0 || fraction > 1)) {
      setError("窗口请填正整数或留空；整理比例需大于 0 且不超过 100%。");
      return;
    }
    setSaving(true);
    setError("");
    try {
      onSaved(await saveModelContext(model.id, reset ? null : tokens, reset ? null : fraction));
      toast(reset ? `已恢复「${model.label || model.model || model.id}」的自动上下文` : `已保存「${model.label || model.model || model.id}」的上下文，下次模型调用生效`);
    } catch (e) {
      setError((e as Error)?.message || "保存失败");
    } finally {
      setSaving(false);
    }
  };

  return <form className="context-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
    <fieldset disabled={saving || disabled}>
      <div className="context-presets" aria-label="上下文挡位">
        {CONTEXT_PRESETS.map((preset) => <button className="context-preset" type="button" key={preset.label}
          disabled={!model.detected_context_window || model.detected_context_window < 256000 || (preset.tokens != null && preset.tokens > model.detected_context_window)}
          aria-pressed={selectedPreset(model)?.label === preset.label} onClick={() => void selectPreset(preset.tokens)}>
          <strong>{preset.label}</strong><span>{(preset.tokens ?? model.detected_context_window)?.toLocaleString() ?? "未识别"} token</span>
        </button>)}
      </div>
      {!model.detected_context_window ? <p className="context-description">无法识别模型窗口，请在高级设置中手动填写上下文长度。</p>
        : model.detected_context_window < 256000 ? <p className="context-description">模型窗口低于 256,000 token，请在高级设置中使用适合该模型的长度。</p>
        : !selectedPreset(model) && <p className="context-description">当前使用自定义上下文长度。</p>}
      <p className="context-description">短为 256K，中为 512K，长跟随模型最大窗口；超过模型上限的挡位不可选。实际整理阈值由高级设置中的比例决定，下次调用生效。</p>
      <details className="context-advanced"><summary>高级设置</summary>
      <label>上下文窗口（token）
        <input className="inp" type="number" min={1} step={1} value={window}
          placeholder={model.detected_context_window ? `自动：${model.detected_context_window.toLocaleString()}` : "留空使用兜底预算"}
          onChange={(event) => setWindow(event.target.value)} />
      </label>
      <label>整理触发比例（%）
        <input className="inp" type="number" min={0.01} max={100} step={0.01} required value={ratio}
          onChange={(event) => setRatio(event.target.value)} />
      </label>
      <p className="context-description">留空跟随模型窗口，默认达到 90% 时整理历史。按模型分别保存；请为输出和工具开销留余量，本地模型受实际启动窗口限制。</p>
      <div className="context-actions">
        <button className="mini-btn primary" type="submit">{saving ? "保存中…" : "保存"}</button>
        <button className="mini-btn" type="button" onClick={() => void save(true)}>恢复自动</button>
      </div>
      </details>
      {disabled && <p className="context-description">当前配置为只读。</p>}
    </fieldset>
    {error && <p role="alert" className="context-error">{error}</p>}
  </form>;
}

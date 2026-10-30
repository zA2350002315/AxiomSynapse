import { useEffect, useId, useRef, useState } from "react";
import { Loading } from "../ui";
import { AlertTriangle, Brain, Check, ChevronDown, Settings } from "../../lib/icons";
import { useUi } from "../../store/ui";
import { filterModels } from "../../lib/modelSelection";

export function ModelSelector({ currentLabel, model, open, chatModels, loading, error, onToggle, onReload, onPick }: {
  currentLabel: string;
  model: string;
  open: boolean;
  chatModels: { id: string; label: string; conn: string }[];
  loading: boolean;
  error: string;
  onToggle: () => void;
  onReload: () => void;
  onPick: (model: { id: string; label: string }) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const [query, setQuery] = useState("");
  const filtered = filterModels(chatModels, query);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!ref.current?.contains(event.target as Node)) onToggle();
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open, onToggle]);
  useEffect(() => {
    if (!open) { setQuery(""); return; }
    if (!loading) ref.current?.querySelector<HTMLElement>(error ? ".model-menu-empty button" : ".model-menu-search")?.focus();
  }, [open, loading, error]);

  return <div className="model-wrap" ref={ref} onBlur={(event) => {
    if (open && event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) onToggle();
  }} onKeyDown={(event) => {
    if (event.key === "Escape" && open) {
      event.stopPropagation(); onToggle(); ref.current?.querySelector<HTMLButtonElement>(".model-trigger")?.focus();
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    if (event.target instanceof HTMLInputElement && ["Home", "End"].includes(event.key)) return;
    event.preventDefault();
    if (!open) { onToggle(); return; }
    const items = Array.from(ref.current?.querySelectorAll<HTMLButtonElement>('[role="option"]') || []);
    if (!items.length) return;
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
      : current < 0 ? (event.key === "ArrowUp" ? items.length - 1 : 0)
      : (current + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
    items[next].focus();
  }}>
    <button type="button" className="model-trigger" onClick={onToggle} aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? menuId : undefined} title={`切换模型（当前：${currentLabel || model || "未选择"}）`}>
      <Brain size={14} /><span>{currentLabel || model || "选择模型"}</span><ChevronDown size={11} />
    </button>
    {open && <div className="model-menu" id={menuId} role="dialog" aria-label="选择聊天模型">
      <div className="model-menu-heading"><strong>选择聊天模型</strong><span>{loading ? "读取中" : error ? "读取失败" : `${chatModels.length} 个可用`}</span></div>
      {loading ? <div className="model-menu-empty" role="status"><Loading text="正在读取模型…" /></div>
        : error ? <div className="model-menu-empty" role="alert"><AlertTriangle size={20} /><strong>模型列表读取失败</strong><p>{error}</p><button onClick={onReload}>重新加载</button></div>
        : chatModels.length === 0 ? <div className="model-menu-empty"><Brain size={24} /><strong>还没有聊天模型</strong><p>添加一个模型连接，验证后就能开始任务。</p></div>
        : <><input className="model-menu-search" type="search" aria-label="搜索模型" placeholder="搜索名称、模型 ID 或连接" value={query} onChange={(event) => setQuery(event.target.value)} />
        {filtered.length === 0 ? <div className="model-menu-empty" role="status"><strong>没有匹配的模型</strong><p>试试其他名称，或清空搜索。</p></div>
        : <div role="listbox" aria-label="聊天模型">{filtered.map((item) => <button type="button" role="option" aria-selected={item.id === model} tabIndex={item.id === model || (!filtered.some((candidate) => candidate.id === model) && item === filtered[0]) ? 0 : -1}
          key={item.id} className={`model-menu-item${item.id === model ? " sel" : ""}`} onClick={() => onPick(item)}>
          <span className="model-name">{item.label}<small>{item.conn}</small></span>{item.id === model && <Check size={15} />}
        </button>)}</div>}</>}
      <button className="model-menu-manage" onClick={() => { onToggle(); useUi.getState().openSettings(); }}><Settings size={14} />管理模型连接<ChevronDown size={12} /></button>
    </div>}
  </div>;
}

import type { ProgramSummary } from "../../types";
import { Zap } from "../../lib/icons";

export function MentionMenu({
  programs,
  selectedIdx,
  loading,
  onHover,
  onPick,
}: {
  programs: ProgramSummary[];
  selectedIdx: number;
  loading: boolean;
  onHover: (idx: number) => void;
  onPick: (program: ProgramSummary) => void;
}) {
  return (
    <div className="slash-pop mention-pop" role="listbox" aria-label="可复用程序提及列表">
      <div className="slash-head mention-head">
        <span><Zap size={12} /> 提及已沉淀程序</span>
        <span className="mention-kbd-hint">↑↓ 选择 · Enter 插入 · Esc 关闭</span>
      </div>
      {loading && programs.length === 0 ? (
        <div className="mention-empty">正在读取程序库…</div>
      ) : programs.length === 0 ? (
        <div className="mention-empty">暂无匹配的程序（完成含产物任务后会自动沉淀）</div>
      ) : (
        programs.map((p, i) => {
          const params = Object.keys(p.input_schema?.properties || {});
          const status = p.routed ? "已毕业" : p.automatic_candidate ? "候选" : "已停用";
          return (
            <button
              key={p.id}
              type="button"
              role="option"
              aria-selected={i === selectedIdx}
              className={"slash-item mention-item" + (i === selectedIdx ? " sel" : "")}
              onMouseEnter={() => onHover(i)}
              onMouseDown={(e) => { e.preventDefault(); onPick(p); }}
            >
              <div className="mention-item-top">
                <span className={`mention-dot ${p.routed ? "ok" : p.automatic_candidate ? "cand" : "muted"}`} title={status} />
                <b className="mention-cap">{p.capability || p.task_description || p.id}</b>
                <code className="mention-id">{p.id}</code>
              </div>
              {params.length > 0 && (
                <div className="mention-params">
                  {params.slice(0, 5).map((k) => (
                    <span key={k} className="mention-param-chip">{k}</span>
                  ))}
                  {params.length > 5 && <span className="mention-param-chip">+{params.length - 5}</span>}
                </div>
              )}
            </button>
          );
        })
      )}
    </div>
  );
}

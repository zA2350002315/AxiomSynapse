import { useEffect, useRef, useState } from "react";
import { Brain, Wrench, Check, X } from "../../lib/icons";

/* 深度思考折叠块：展示推理模型的 reasoning 过程（可展开/收起） */
export function ThinkingBlock({
  lines,
  tools,
  streaming,
}: {
  lines: string[];
  tools?: { name: string; ok: boolean; dur?: number }[];
  /** 实时思考中：首段内容从空长出时自动展开一次（看到字逐帧冒出），
      之后用户手动收起不再打扰；历史消息/非流式不受影响 */
  streaming?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const autoOpened = useRef(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (streaming && !autoOpened.current && lines.length > 0) {
      autoOpened.current = true;
      setOpen(true);
    }
  }, [streaming, lines.length]);
  // 实时跟随：思考逐字增长时贴底滚动（streaming 期间打开即保持看最新字；
  // 结束后停止，用户可自由回看历史段）
  useEffect(() => {
    if (open && streaming && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [open, streaming, lines]);
  /* 有思考段 → 深度思考；没有（非推理模型）但有工具调用 → 执行步骤兜底。
     两者都没有则不渲染——保证"折叠条"出现即有内容。 */
  if (lines.length === 0 && (!tools || tools.length === 0)) return null;
  const isThought = lines.length > 0;
  return (
    <div className="think-wrap">
      <button className="think-toggle" onClick={() => setOpen(!open)}>
        {isThought
          ? <><Brain size={13} className={streaming ? "brain-icon" : undefined} /> {open ? "收起思考" : (streaming ? `思考中…（${lines.length} 段）` : `深度思考（${lines.length} 段）`)}</>
          : <><Wrench size={13} /> {open ? "收起步骤" : `执行步骤（${tools!.length} 步）`}</>}
      </button>
      {open && (
        <div className="think-body" ref={bodyRef}>
          {isThought
            ? lines.map((t, i) => { const isLast = i === lines.length - 1; return ( <div key={i} className={"think-seg" + (isLast && streaming ? " generating" : "")}> <span className="think-tag">第 {i + 1} 轮</span> <div className="think-line">{t}{isLast && streaming && <span className="think-caret" />}</div> </div> ); })
            : tools!.map((t, i) => (
                <div key={i} className="think-seg">
                  <span className="think-tag">
                    {t.ok ? <Check size={10} /> : <X size={10} />} {i + 1}
                  </span>
                  <div className="think-line">
                    <b>{t.name}</b>
                    {t.dur !== undefined && ` · ${t.dur < 1000 ? `${t.dur}ms` : `${(t.dur / 1000).toFixed(1)}s`}`}
                  </div>
                </div>
              ))}
        </div>
      )}
    </div>
  );
}



import { useEffect, useRef } from "react";
import { useUi } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";

/** 自定义确认弹层：沙箱 iframe 中浏览器原生 confirm 被禁，必须自实现 */
export default function ConfirmDialog() {
  const msg = useUi((s) => s.confirmMsg);
  const yes = useUi((s) => s.confirmYes);
  const no = useUi((s) => s.confirmNo);
  const boxRef = useRef<HTMLDivElement>(null);
  useFocusTrap(boxRef, !!msg);

  // Esc 关闭（等同取消）
  useEffect(() => {
    if (!msg) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        no();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [msg, no]);

  return (
    <div id="confirmMask" className={"confirm-mask" + (msg ? " show" : "")} onClick={(e) => { if (e.target === e.currentTarget) no(); }}>
      <div className="confirm-box" ref={boxRef} role="dialog" aria-modal="true" aria-label="确认操作">
        <div id="confirmText" className="confirm-text">
          {msg}
        </div>
        <div className="confirm-btns">
          <button className="c-no" onClick={no}>
            取消
          </button>
          <button className="c-ok" onClick={yes}>
            确认
          </button>
        </div>
      </div>
    </div>
  );
}

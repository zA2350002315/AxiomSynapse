import { useEffect, useRef } from "react";
import { useUi } from "../store/ui";
import { useFocusTrap } from "../hooks/useFocusTrap";

/** 生成图点击放大 */
export default function Lightbox() {
  const src = useUi((s) => s.lightboxSrc);
  const close = useUi((s) => s.closeLightbox);
  const boxRef = useRef<HTMLDivElement>(null);
  useFocusTrap(boxRef, !!src);

  useEffect(() => {
    if (!src) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !useUi.getState().confirmMsg) {
        e.preventDefault();
        e.stopPropagation();
        close();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [src, close]);

  return (
    <div
      id="imgLightbox"
      ref={boxRef}
      role="dialog"
      aria-modal="true"
      aria-label="图片预览"
      tabIndex={0}
      className={src ? "show" : ""}
      onClick={close}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") close(); }}
    >
      {src ? <img src={src} alt="生成图预览" /> : null}
    </div>
  );
}

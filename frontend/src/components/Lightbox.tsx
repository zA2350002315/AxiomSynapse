import { useEffect } from "react";
import { useUi } from "../store/ui";

/** 生成图点击放大 */
export default function Lightbox() {
  const src = useUi((s) => s.lightboxSrc);
  const close = useUi((s) => s.closeLightbox);

  useEffect(() => {
    if (!src) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [src, close]);

  return (
    <div
      id="imgLightbox"
      role="button"
      tabIndex={0}
      aria-label="关闭图片预览"
      className={src ? "show" : ""}
      onClick={close}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") close(); }}
    >
      {src ? <img src={src} alt="生成图预览" /> : null}
    </div>
  );
}

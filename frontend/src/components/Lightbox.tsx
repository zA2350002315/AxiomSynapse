import { useUi } from "../store/ui";

/** 生成图点击放大 */
export default function Lightbox() {
  const src = useUi((s) => s.lightboxSrc);
  const close = useUi((s) => s.closeLightbox);
  return (
    <div id="imgLightbox" className={src ? "show" : ""} onClick={close}>
      {src ? <img src={src} alt="生成图" /> : null}
    </div>
  );
}

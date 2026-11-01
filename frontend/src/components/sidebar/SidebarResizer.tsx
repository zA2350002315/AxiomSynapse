import { useEffect, useRef, useState } from "react";

const DEFAULT_WIDTH = 250;
const clamp = (value: number) => Math.round(Math.max(220, Math.min(420, window.innerWidth - 380, value)));

export function SidebarResizer() {
  const [width, setWidth] = useState(() => {
    try {
      const saved = Number(localStorage.getItem("synapse_sidebar_width"));
      return Number.isFinite(saved) && saved > 0 ? clamp(saved) : DEFAULT_WIDTH;
    } catch { return DEFAULT_WIDTH; }
  });
  const start = useRef<{ x: number; width: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  useEffect(() => { document.documentElement.style.setProperty("--nav-width", `${width}px`); }, [width]);
  useEffect(() => {
    document.body.classList.toggle("sidebar-resizing", dragging);
    return () => document.body.classList.remove("sidebar-resizing");
  }, [dragging]);
  useEffect(() => {
    const resize = () => { if (window.innerWidth > 760) setWidth(value => clamp(value)); };
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const save = (value: number) => { try { localStorage.setItem("synapse_sidebar_width", String(value)); } catch { /* Resizing remains available without storage. */ } };
  const finish = () => { if (start.current) { start.current = null; setDragging(false); save(width); } };
  return <div className="sidebar-resizer" role="separator" tabIndex={0} aria-label="调整侧栏宽度"
    aria-orientation="vertical" aria-valuemin={220} aria-valuemax={420} aria-valuenow={width}
    title="拖动调整侧栏，双击恢复默认；方向键微调"
    onPointerDown={event => {
      if (event.button !== 0) return;
      event.preventDefault(); event.currentTarget.focus(); event.currentTarget.setPointerCapture(event.pointerId);
      start.current = { x: event.clientX, width }; setDragging(true);
    }}
    onPointerMove={event => { if (start.current) setWidth(clamp(start.current.width + event.clientX - start.current.x)); }}
    onPointerUp={finish} onPointerCancel={finish} onLostPointerCapture={finish}
    onDoubleClick={() => { setWidth(DEFAULT_WIDTH); save(DEFAULT_WIDTH); }}
    onKeyDown={event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = clamp(event.key === "Home" ? 220 : event.key === "End" ? 420 : width + (event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 32 : 8));
      setWidth(next); save(next);
    }}><span /></div>;
}

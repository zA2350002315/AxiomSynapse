import { useEffect, useRef } from "react";

interface Particle {
  x: number;
  y: number;
  r: number;
  s: number;
  tw: number;
  tws: number;
  c: string;
}
interface Meteor {
  x: number;
  y: number;
  vx: number;
  vy: number;
  life: number;
}

const COLORS = ["255,92,158", "215,72,138", "255,126,179"];

/** 星尘粒子背景：差异化闪烁 + 偶发流星（原 bg.js 的 React 版） */
export default function StarField() {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const cv = ref.current;
    if (!cv) return;
    const ctx = cv.getContext("2d");
    if (!ctx) return;

    let W = 0;
    let H = 0;
    let ps: Particle[] = [];
    let meteors: Meteor[] = [];
    let raf = 0;

    const resize = () => {
      W = cv.width = window.innerWidth;
      H = cv.height = window.innerHeight;
      ps = Array.from({ length: Math.min(110, Math.floor(W / 14)) }, () => ({
        x: Math.random() * W,
        y: Math.random() * H,
        r: Math.random() * 1.4 + 0.4,
        s: Math.random() * 0.35 + 0.08,
        tw: Math.random() * 6.28,
        tws: 1 + Math.random() * 2.4,
        c: COLORS[Math.floor(Math.random() * 3)],
      }));
    };
    resize();
    window.addEventListener("resize", resize);

    const meteorTimer = window.setInterval(() => {
      if (meteors.length < 2)
        meteors.push({
          x: Math.random() * W * 0.7 + W * 0.2,
          y: Math.random() * H * 0.25,
          vx: -(5 + Math.random() * 4),
          vy: 2.5 + Math.random() * 1.5,
          life: 1,
        });
    }, 5200);

    const loop = () => {
      ctx.clearRect(0, 0, W, H);
      const t = Date.now() / 1000;
      for (const p of ps) {
        p.y -= p.s;
        if (p.y < -2) {
          p.y = H + 2;
          p.x = Math.random() * W;
        }
        const b = 0.35 + 0.55 * Math.abs(Math.sin(p.tw + p.tws * t));
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, 7);
        ctx.fillStyle = `rgba(${p.c},${b})`;
        ctx.fill();
      }
      for (const m of meteors) {
        m.x += m.vx;
        m.y += m.vy;
        m.life -= 0.018;
        ctx.beginPath();
        ctx.moveTo(m.x, m.y);
        ctx.lineTo(m.x - m.vx * 5, m.y - m.vy * 5);
        ctx.strokeStyle = `rgba(255,92,158,${Math.max(0, m.life) * 0.85})`;
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(m.x, m.y, 1.4, 0, 7);
        ctx.fillStyle = `rgba(215,72,138,${Math.max(0, m.life)})`;
        ctx.fill();
      }
      meteors = meteors.filter((m) => m.life > 0);
      raf = requestAnimationFrame(loop);
    };
    loop();

    return () => {
      cancelAnimationFrame(raf);
      clearInterval(meteorTimer);
      window.removeEventListener("resize", resize);
    };
  }, []);

  return <canvas id="stars" ref={ref} />;
}

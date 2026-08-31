import { useEffect, useRef } from "react";

interface Particle {
  x: number;
  y: number;
  r: number;
  s: number;
  tw: number;
  tws: number;
  c: string;
  star: boolean; // 四角星 ✦（二次元闪烁星）vs 圆点星尘
  rot: number;
}
interface Meteor {
  x: number;
  y: number;
  vx: number;
  vy: number;
  life: number;
}

const COLORS = ["255,92,158", "215,72,138", "255,126,179", "168,130,230", "196,150,240"];

/** 画四角星（二次元 ✦）：中心菱形 + 内凹弧，随时间缓慢旋转 */
function drawStar(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, rot: number, color: string, alpha: number) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(rot);
  ctx.fillStyle = `rgba(${color},${alpha})`;
  ctx.beginPath();
  const s = r;
  ctx.moveTo(0, -s * 2);
  ctx.quadraticCurveTo(0.32 * s, -0.32 * s, s * 2, 0);
  ctx.quadraticCurveTo(0.32 * s, 0.32 * s, 0, s * 2);
  ctx.quadraticCurveTo(-0.32 * s, 0.32 * s, -s * 2, 0);
  ctx.quadraticCurveTo(-0.32 * s, -0.32 * s, 0, -s * 2);
  ctx.fill();
  // 中心亮芯
  ctx.beginPath();
  ctx.arc(0, 0, s * 0.55, 0, 7);
  ctx.fillStyle = `rgba(255,255,255,${alpha * 0.55})`;
  ctx.fill();
  ctx.restore();
}

/** 星尘粒子背景：差异化闪烁 + 四角星点缀 + 偶发流星（粉紫二次元版） */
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
      ps = Array.from({ length: Math.min(120, Math.floor(W / 13)) }, () => ({
        x: Math.random() * W,
        y: Math.random() * H,
        r: Math.random() * 1.4 + 0.4,
        s: Math.random() * 0.35 + 0.08,
        tw: Math.random() * 6.28,
        tws: 1 + Math.random() * 2.4,
        c: COLORS[Math.floor(Math.random() * COLORS.length)],
        star: Math.random() < 0.22, // ~22% 是四角星
        rot: Math.random() * 6.28,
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
        if (p.star) {
          drawStar(ctx, p.x, p.y, p.r * 1.6, p.rot + t * 0.25, p.c, b);
        } else {
          ctx.beginPath();
          ctx.arc(p.x, p.y, p.r, 0, 7);
          ctx.fillStyle = `rgba(${p.c},${b})`;
          ctx.fill();
        }
      }
      for (const m of meteors) {
        m.x += m.vx;
        m.y += m.vy;
        m.life -= 0.018;
        const life = Math.max(0, m.life);
        // 渐变尾迹
        const tail = 6;
        const grad = ctx.createLinearGradient(m.x, m.y, m.x - m.vx * tail, m.y - m.vy * tail);
        grad.addColorStop(0, `rgba(255,140,190,${life * 0.9})`);
        grad.addColorStop(0.6, `rgba(200,140,235,${life * 0.4})`);
        grad.addColorStop(1, "rgba(200,140,235,0)");
        ctx.beginPath();
        ctx.moveTo(m.x, m.y);
        ctx.lineTo(m.x - m.vx * tail, m.y - m.vy * tail);
        ctx.strokeStyle = grad;
        ctx.lineWidth = 2;
        ctx.lineCap = "round";
        ctx.stroke();
        // 头部光晕 + 亮芯
        ctx.save();
        ctx.shadowBlur = 8;
        ctx.shadowColor = "rgba(255,120,180,0.9)";
        ctx.beginPath();
        ctx.arc(m.x, m.y, 1.6, 0, 7);
        ctx.fillStyle = `rgba(255,235,246,${life})`;
        ctx.fill();
        ctx.restore();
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

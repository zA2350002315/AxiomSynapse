import { useEffect, useRef, useState } from "react";

/**
 * 60fps 自适应平滑流式吐字 Hook：
 * - 上游 SSE 分片往往以 80~250ms 间隔突发到达（几十到上百字），直接渲染会出现“一块块蹦出”的卡顿感；
 * - 本 Hook 在每帧 rAF 里按积压长度自适应追赶（积压少时丝滑 2~4 字/帧，大段代码时自动提速至 28% 积压/帧），
 *   既保持 60fps 丝滑视觉，又不会在高速吐字时拖尾落后。
 */
export function useSmoothStream(target: string, active = true): string {
  const [len, setLen] = useState(() => (active ? 0 : target.length));
  const targetRef = useRef(target);
  const lenRef = useRef(len);
  const rafRef = useRef<number | null>(null);

  targetRef.current = target;
  lenRef.current = len;

  useEffect(() => {
    if (!active) {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      setLen(target.length);
      return;
    }

    // 目标变短（如重新生成或切换消息）时立即重置
    if (target.length < lenRef.current) {
      lenRef.current = target.length;
      setLen(target.length);
    }

    if (lenRef.current >= target.length) return;
    if (rafRef.current !== null) return;

    const tick = () => {
      const full = targetRef.current;
      const cur = lenRef.current;
      const backlog = full.length - cur;
      if (backlog <= 0) {
        rafRef.current = null;
        return;
      }
      // 自适应步长：少量积压平滑 2~4 字，大量积压按 28% 指数追赶，避免拖尾
      const step = backlog <= 12
        ? Math.min(backlog, 2)
        : backlog <= 60
          ? Math.max(3, Math.ceil(backlog * 0.18))
          : Math.max(12, Math.ceil(backlog * 0.28));
      const next = Math.min(full.length, cur + step);
      lenRef.current = next;
      setLen(next);
      if (next < full.length) {
        rafRef.current = requestAnimationFrame(tick);
      } else {
        rafRef.current = null;
      }
    };

    rafRef.current = requestAnimationFrame(tick);
  }, [target, active]);

  useEffect(() => {
    return () => {
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  return active ? target.slice(0, len) : target;
}

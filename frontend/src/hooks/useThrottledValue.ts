import { useEffect, useRef, useState } from "react";

/** 节流值：流式期间降低 Markdown 重渲染频率（默认 150ms ≈ 7fps，人眼流畅且省性能）。
 *  非流式时立即返回最新值，无延迟。 */
export function useThrottledValue<T>(value: T, delay = 150, active = true): T {
  const [throttled, setThrottled] = useState(value);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(value);
  latest.current = value;

  useEffect(() => {
    if (!active) {
      setThrottled(value);
      return;
    }
    if (timer.current) return; // 已有待刷新，等定时器统一取最新值
    timer.current = setTimeout(() => {
      timer.current = null;
      setThrottled(latest.current);
    }, delay);
    return () => {
      if (timer.current) {
        clearTimeout(timer.current);
        timer.current = null;
      }
    };
  }, [value, delay, active]);

  // 非流式立即同步
  useEffect(() => {
    if (!active) setThrottled(value);
  }, [active, value]);

  return throttled;
}

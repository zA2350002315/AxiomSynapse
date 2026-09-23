import { useEffect, useRef, useState } from "react";

/** 节流值：leading edge 立即更新 + trailing edge 确保最后一次同步。
 *  流式期间每 ~150ms 更新一次（约 7fps），第一个字符立即显示，无延迟感。
 *  非流式时立即返回最新值。 */
export function useThrottledValue<T>(value: T, delay = 150, active = true): T {
  const [throttled, setThrottled] = useState(value);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(value);
  const hasPending = useRef(false);
  latest.current = value;

  useEffect(() => {
    if (!active) {
      setThrottled(value);
      return;
    }
    // leading edge：如果没有待执行的定时器，立即更新
    if (!timer.current) {
      setThrottled(value);
      hasPending.current = false;
      timer.current = setTimeout(() => {
        timer.current = null;
        // trailing edge：如果期间有新值，再更新一次
        if (hasPending.current) {
          setThrottled(latest.current);
          hasPending.current = false;
        }
      }, delay);
    } else {
      // 已有定时器，标记有新值等待 trailing edge 同步
      hasPending.current = true;
    }
    return () => {
      // 不清理定时器，让 trailing edge 正常执行
    };
  }, [value, delay, active]);

  // 非流式立即同步
  useEffect(() => {
    if (!active) {
      setThrottled(value);
      if (timer.current) {
        clearTimeout(timer.current);
        timer.current = null;
      }
    }
  }, [active, value]);

  // 组件卸载时清理
  useEffect(() => {
    return () => {
      if (timer.current) {
        clearTimeout(timer.current);
        timer.current = null;
      }
    };
  }, []);

  return throttled;
}

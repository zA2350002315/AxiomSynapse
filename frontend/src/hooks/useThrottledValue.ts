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
    if (!timer.current) {
      setThrottled(value);
      hasPending.current = false;
      timer.current = setTimeout(() => {
        timer.current = null;
        if (hasPending.current) {
          setThrottled(latest.current);
          hasPending.current = false;
        }
      }, delay);
    } else {
      hasPending.current = true;
    }
    return () => {
    };
  }, [value, delay, active]);

  useEffect(() => {
    if (!active) {
      setThrottled(value);
      if (timer.current) {
        clearTimeout(timer.current);
        timer.current = null;
      }
    }
  }, [active, value]);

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

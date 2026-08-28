import { useEffect } from "react";
import { useUi } from "../store/ui";

const NOISE = ["favicon", "404"];
const isNoise = (s: string) => NOISE.some((n) => s.includes(n));

/** 运行时错误可见化：把未捕获错误显示在页面角落，无需开 F12 即可排查 */
export default function ErrorBar() {
  const errMsg = useUi((s) => s.errMsg);
  const showErr = useUi((s) => s.showErr);
  const clearErr = useUi((s) => s.clearErr);

  useEffect(() => {
    const onErr = (e: ErrorEvent) => {
      const msg = e.message || "";
      if (!msg || isNoise(msg)) return;
      showErr(msg);
    };
    const onRej = (e: PromiseRejectionEvent) => {
      const r = (e.reason instanceof Error ? e.reason.message : String(e.reason ?? "")) || "";
      if (!r || isNoise(r)) return;
      showErr(r);
    };
    window.addEventListener("error", onErr);
    window.addEventListener("unhandledrejection", onRej);
    return () => {
      window.removeEventListener("error", onErr);
      window.removeEventListener("unhandledrejection", onRej);
    };
  }, [showErr]);

  if (!errMsg) return null;
  return (
    <div id="errBar" title="点击关闭" onClick={clearErr}>
      ⚠ {errMsg}
    </div>
  );
}

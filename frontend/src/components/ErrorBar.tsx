import { useEffect } from "react";
import { useUi } from "../store/ui";
import { isRetryable } from "../lib/api";
import { reportClientError } from "../lib/clientLog";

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
      reportClientError({
        level: "error", message: msg,
        stack: e.error instanceof Error ? e.error.stack : "",
        url: e.filename, line: e.lineno, col: e.colno,
      });
    };
    const onRej = (e: PromiseRejectionEvent) => {
      const reason = e.reason;
      const r = (reason instanceof Error ? reason.message : String(reason ?? "")) || "";
      if (!r || isNoise(r)) return;
      showErr(r);
      reportClientError({
        level: "unhandledrejection", message: r,
        stack: reason instanceof Error ? reason.stack : "",
      });
    };
    window.addEventListener("error", onErr);
    window.addEventListener("unhandledrejection", onRej);
    return () => {
      window.removeEventListener("error", onErr);
      window.removeEventListener("unhandledrejection", onRej);
    };
  }, [showErr]);

  if (!errMsg) return null;

  const retryable = isRetryable(errMsg);

  const handleRetry = () => {
    clearErr();
    setTimeout(() => window.location.reload(), 300);
  };

  return (
    <div id="errBar" className="err-bar-friendly">
      <span className="err-bar-msg" title={errMsg}>⚠ {errMsg}</span>
      <div className="err-bar-actions">
        {retryable && (
          <button className="err-bar-retry" onClick={handleRetry}>
            重试
          </button>
        )}
        <button className="err-bar-close" onClick={clearErr} title="关闭">✕</button>
      </div>
    </div>
  );
}

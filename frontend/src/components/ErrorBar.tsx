import { useEffect, useState } from "react";
import { useUi } from "../store/ui";
import { isRetryable } from "../lib/api";
import { isResizeObserverNotification, reportClientError } from "../lib/clientLog";

const NOISE = ["favicon", "404"];
const isNoise = (s: string) => NOISE.some((n) => s.includes(n));

/** 运行时错误可见化：把未捕获错误显示在页面角落，无需开 F12 即可排查。
 *  支持展开技术详情（堆栈/URL/行列号）与一键复制。 */
export default function ErrorBar() {
  const errMsg = useUi((s) => s.errMsg);
  const errDetail = useUi((s) => s.errDetail);
  const showErr = useUi((s) => s.showErr);
  const clearErr = useUi((s) => s.clearErr);

  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const onErr = (e: ErrorEvent) => {
      const msg = e.message || "";
      if (!msg || isNoise(msg)) return;
      if (isResizeObserverNotification(msg)) {
        reportClientError({ level: "warning", message: msg, url: e.filename, line: e.lineno, col: e.colno });
        return;
      }
      const detail = [
        e.error instanceof Error ? e.error.stack : "",
        e.filename ? `at ${e.filename}:${e.lineno}:${e.colno}` : "",
      ].filter(Boolean).join("\n");
      showErr(msg, detail);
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
      const stack = reason instanceof Error ? reason.stack : "";
      showErr(r, stack);
      reportClientError({
        level: "unhandledrejection", message: r,
        stack,
      });
    };
    window.addEventListener("error", onErr);
    window.addEventListener("unhandledrejection", onRej);
    return () => {
      window.removeEventListener("error", onErr);
      window.removeEventListener("unhandledrejection", onRej);
    };
  }, [showErr]);

  // 错误更换时重置展开/复制态
  useEffect(() => {
    setExpanded(false);
    setCopied(false);
  }, [errMsg]);

  if (!errMsg) return null;

  const retryable = isRetryable(errMsg);
  const fullText = errDetail ? `${errMsg}\n\n${errDetail}` : errMsg;

  const handleCopy = () => {
    const done = () => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    };
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(fullText).then(done).catch(() => {
        fallbackCopy(fullText);
        done();
      });
    } else {
      fallbackCopy(fullText);
      done();
    }
  };

  const handleRetry = () => {
    clearErr();
    setTimeout(() => window.location.reload(), 300);
  };

  return (
    <div id="errBar" className="err-bar-friendly" role="alert">
      <span className="err-bar-msg" title={errMsg}>⚠ {errMsg}</span>
      <div className="err-bar-actions">
        {errDetail && (
          <button
            className="err-bar-detail-btn"
            aria-expanded={expanded}
            onClick={() => setExpanded((v) => !v)}
            title="展开/收起错误详情"
          >
            {expanded ? "收起详情 ▴" : "详情 ▾"}
          </button>
        )}
        <button className="err-bar-copy-btn" onClick={handleCopy} title="复制完整错误信息">
          {copied ? "✓ 已复制" : "复制"}
        </button>
        {retryable && (
          <button className="err-bar-retry" onClick={handleRetry}>
            重试
          </button>
        )}
        <button className="err-bar-close" onClick={clearErr} title="关闭" aria-label="关闭错误提示">✕</button>
      </div>
      {expanded && errDetail && (
        <pre className="err-bar-detail">{errDetail}</pre>
      )}
    </div>
  );
}

/** 剪贴板 API 不可用（非安全上下文等）时的降级复制 */
function fallbackCopy(text: string) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); } catch { /* ignore */ }
  document.body.removeChild(ta);
}

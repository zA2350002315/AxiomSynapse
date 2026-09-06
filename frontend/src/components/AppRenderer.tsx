import { useState, useRef, useEffect, useMemo } from "react";
import { RefreshCw, Code, ExternalLink } from "../lib/icons";

interface AppRendererProps {
  /** HTML 源码（<!DOCTYPE html> 或片段） */
  html: string;
  /** 应用标题（从 <title> 提取或默认） */
  title?: string;
}

/**
 * 可交互应用渲染器：把 AI 生成的 HTML 用 sandbox iframe 跑起来。
 * 安全策略：allow-scripts 但不 allow-same-origin，iframe 无法访问父页面 DOM/cookie；
 * 不 allow-popups、不 allow-forms（表单提交会被拦截，但 JS 内部状态不受影响）。
 */
export function AppRenderer({ html, title }: AppRendererProps) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [loading, setLoading] = useState(true);
  const [showCode, setShowCode] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  // 从 HTML 提取 <title>
  const appTitle = useMemo(() => {
    if (title) return title;
    const m = html.match(/<title[^>]*>([^<]+)<\/title>/i);
    return m ? m[1].trim() : "可交互应用";
  }, [html, title]);

  // 构造完整 HTML（如果用户给的是片段，补上基本结构）
  const fullHtml = useMemo(() => {
    if (html.trim().toLowerCase().startsWith("<!doctype") || html.trim().toLowerCase().startsWith("<html")) {
      return html;
    }
    return `<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; }
</style>
</head>
<body>
${html}
</body>
</html>`;
  }, [html]);

  // srcDoc 用 blob URL 避免 srcDoc 长度限制和某些浏览器的兼容性问题
  const blobUrl = useMemo(() => {
    const blob = new Blob([fullHtml], { type: "text/html" });
    return URL.createObjectURL(blob);
  }, [fullHtml, reloadKey]);

  useEffect(() => {
    return () => {
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    };
  }, [blobUrl]);

  const handleReload = () => {
    setLoading(true);
    setReloadKey((k) => k + 1);
  };

  const handleOpenNewTab = () => {
    const w = window.open();
    if (w) {
      w.document.write(fullHtml);
      w.document.close();
    }
  };

  return (
    <div className="app-renderer">
      <div className="app-renderer-header">
        <div className="app-renderer-title">
          <span className="app-renderer-icon">⚡</span>
          <span className="app-renderer-name" title={appTitle}>{appTitle}</span>
        </div>
        <div className="app-renderer-actions">
          <button
            className="app-renderer-btn"
            onClick={() => setShowCode(!showCode)}
            title={showCode ? "隐藏源码" : "查看源码"}
          >
            <Code size={14} />
          </button>
          <button
            className="app-renderer-btn"
            onClick={handleReload}
            title="刷新应用"
          >
            <RefreshCw size={14} />
          </button>
          <button
            className="app-renderer-btn"
            onClick={handleOpenNewTab}
            title="在新标签页打开"
          >
            <ExternalLink size={14} />
          </button>
        </div>
      </div>

      {showCode && (
        <div className="app-renderer-code">
          <pre><code>{html}</code></pre>
        </div>
      )}

      <div className="app-renderer-frame-wrap">
        {loading && (
          <div className="app-renderer-loading">
            <div className="app-renderer-spinner" />
            <span>正在启动应用…</span>
          </div>
        )}
        <iframe
          key={reloadKey}
          ref={iframeRef}
          src={blobUrl}
          className="app-renderer-frame"
          sandbox="allow-scripts"
          onLoad={() => setLoading(false)}
          title={appTitle}
        />
      </div>
    </div>
  );
}

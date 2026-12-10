import { useState, useRef, useMemo, useCallback } from "react";
import { RefreshCw, Code, ExternalLink, Copy, Check } from "../lib/icons";

interface AppRendererProps {
  html: string;
  title?: string;
}

/**
 * 可交互应用渲染器：把 AI 生成的 HTML 用 iframe 跑起来。
 * 用 srcDoc + allow-same-origin，允许加载外部图片/资源（如 ComfyUI）。
 * 自动高度：iframe onLoad 时读取 body scrollHeight 自适应。
 */
export function AppRenderer({ html, title }: AppRendererProps) {
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [loading, setLoading] = useState(true);
  const [showCode, setShowCode] = useState(false);
  const [copied, setCopied] = useState(false);
  const [height, setHeight] = useState(400);
  const [reloadKey, setReloadKey] = useState(0);

  const appTitle = useMemo(() => {
    if (title) return title;
    const m = html.match(/<title[^>]*>([^<]+)<\/title>/i);
    return m ? m[1].trim() : "可交互应用";
  }, [html, title]);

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
  img { max-width: 100%; }
</style>
</head>
<body>
${html}
</body>
</html>`;
  }, [html]);

  const handleLoad = useCallback(() => {
    setLoading(false);
    const doc = iframeRef.current?.contentDocument;
    if (doc) {
      const h = Math.max(doc.body.scrollHeight, doc.documentElement.scrollHeight, 200);
      setHeight(Math.min(h + 20, 1200));
    }
  }, []);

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

  const handleCopy = () => {
    navigator.clipboard.writeText(html).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };

  return (
    <div className="app-renderer">
      <div className="app-renderer-header">
        <div className="app-renderer-title">
          <span className="app-renderer-icon">⚡</span>
          <span className="app-renderer-name" title={appTitle}>{appTitle}</span>
        </div>
        <div className="app-renderer-actions">
          <button className="app-renderer-btn" onClick={handleCopy} title={copied ? "已复制源码" : "复制源码"}>
            {copied ? <Check size={14} /> : <Copy size={14} />}
          </button>
          <button
            className={"app-renderer-btn" + (showCode ? " active" : "")}
            aria-pressed={showCode}
            onClick={() => setShowCode(!showCode)}
            title={showCode ? "返回应用预览" : "查看源码"}
          >
            <Code size={14} />
          </button>
          <button className="app-renderer-btn" onClick={handleReload} title="刷新应用">
            <RefreshCw size={14} />
          </button>
          <button className="app-renderer-btn" onClick={handleOpenNewTab} title="在新标签页打开">
            <ExternalLink size={14} />
          </button>
        </div>
      </div>

      {showCode && (
        <div className="app-renderer-code">
          <pre><code>{html}</code></pre>
        </div>
      )}

      <div className="app-renderer-frame-wrap" style={{ height, display: showCode ? "none" : undefined }}>
        {loading && (
          <div className="app-renderer-loading">
            <div className="app-renderer-spinner" />
            <span>正在启动应用…</span>
          </div>
        )}
        <iframe
          key={reloadKey}
          ref={iframeRef}
          srcDoc={fullHtml}
          className="app-renderer-frame"
          style={{ height }}
          sandbox="allow-scripts allow-same-origin"
          onLoad={handleLoad}
          title={appTitle}
        />
      </div>
    </div>
  );
}

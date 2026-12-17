import { useMemo } from "react";
import { ExternalLink, Zap } from "../lib/icons";
import { useUi } from "../store/ui";

interface AppRendererProps {
  html: string;
  title?: string;
}

/**
 * 交互应用极简入口条：不再在窄对话气泡里硬塞大 iframe，
 * 统一交给右侧 Codex 分屏面板（app-preview）全高度沉浸渲染，点击可随时唤起/聚焦。
 */
export function AppRenderer({ html, title }: AppRendererProps) {
  const openOrFocusDockTab = useUi((s) => s.openOrFocusDockTab);

  const appTitle = useMemo(() => {
    if (title) return title;
    const m = html.match(/<title[^>]*>([^<]+)<\/title>/i);
    return m ? m[1].trim() : "交互应用预览";
  }, [html, title]);

  const fullHtml = useMemo(() => {
    const trimmed = html.trim();
    if (trimmed.toLowerCase().startsWith("<!doctype") || trimmed.toLowerCase().startsWith("<html")) {
      return trimmed;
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
${trimmed}
</body>
</html>`;
  }, [html]);

  return (
    <button
      type="button"
      className="app-dock-pill"
      onClick={() => openOrFocusDockTab("app-preview", fullHtml, appTitle)}
      title="在右侧面板打开交互预览"
    >
      <span className="app-dock-pill-ic"><Zap size={14} /></span>
      <span className="app-dock-pill-title">{appTitle}</span>
      <span className="app-dock-pill-cta">
        右侧面板预览 <ExternalLink size={12} />
      </span>
    </button>
  );
}

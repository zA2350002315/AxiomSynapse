import { memo, useState, useCallback, useEffect, useRef, useMemo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { useUi } from "../store/ui";
import { AppRenderer } from "./AppRenderer";
import { Copy, Check, Download } from "../lib/icons";
import { FileText, Folder } from "lucide-react";

const FILE_EXT_RE = /\.(?:md|markdown|mdx|html?|css|scss|less|js|jsx|mjs|cjs|ts|tsx|py|json|jsonl|ya?ml|toml|txt|log|csv|sql|sh|bash|zsh|bat|cmd|ps1|xml|ini|cfg|conf|env|rs|go|java|kt|c|cpp|cc|h|hpp|vue|svelte|svg|png|jpe?g|gif|webp|pdf)$/i;

/** 判断 href 是否为本地文件/目录链接（file:// 或相对本地路径），拦截后在右侧工作台直接打开 */
export function isLocalFileHref(href?: string): boolean {
  if (!href) return false;
  const trimmed = href.trim();
  if (!trimmed || trimmed.startsWith("#")) return false;
  if (/^file:\/\//i.test(trimmed)) return true;
  if (/^(?:https?|mailto|tel|data|javascript|blob):/i.test(trimmed)) return false;
  if (/^[A-Za-z]:[\\/]/.test(trimmed)) return true;
  const clean = trimmed.split(/[?#]/)[0];
  return FILE_EXT_RE.test(clean) || /[\\/]/.test(clean);
}

/** 规范化本地链接路径（解码 URI、去除 file:/// 前缀和行号锚点） */
export function normalizeLocalPath(href: string): string {
  let s = href.trim().split(/[?#]/)[0];
  try {
    s = decodeURIComponent(s);
  } catch { /* keep raw */ }
  s = s.replace(/^file:\/\/\/?/i, "");
  if (/^\/[A-Za-z]:/.test(s)) s = s.slice(1);
  return s;
}

/** 判断行内 code 文本是否像本地文件或目录路径（如 `C:\AMS\workspace_audit.md`、`agent-loop.html`、`.scratch\render`） */
export function looksLikeFilePath(raw: string): "file" | "dir" | null {
  const s = raw.trim();
  if (!s || s.length > 220 || /\s/.test(s)) return null;
  if (/^(?:https?|ftp|mailto|ws|wss):\/\//i.test(s)) return null;
  if (/^[0-9]+(?:[/.][0-9]+)+$/.test(s)) return null; // 排除版本号/比例如 1/2、3.14
  if (/^\.[a-z0-9]{1,8}$/i.test(s)) return null; // 排除纯扩展名如 .py / .html / .md
  if (/^[A-Za-z]:[\\/][^\s<>"'|?*]+$/.test(s)) {
    return FILE_EXT_RE.test(s) ? "file" : "dir";
  }
  if (FILE_EXT_RE.test(s) && /^[\w.@\-\\/]+$/.test(s)) {
    return "file";
  }
  if (/^(?:\.\.?[\\/])?\.?[\w@\-]+(?:[\\/][\w.@\-]+)+$/.test(s) && !s.startsWith("v")) {
    return FILE_EXT_RE.test(s) ? "file" : "dir";
  }
  return null;
}

let mermaidPromise: Promise<any> | null = null;
function loadMermaid(): Promise<any> {
  if (!mermaidPromise) {
    mermaidPromise = import("mermaid").then((mod) => mod.default);
  }
  return mermaidPromise;
}

let mermaidSeq = 0;

function isDarkTheme(): boolean {
  return document.documentElement.getAttribute("data-theme") === "dark";
}

/** 粗略检测正文是否包含数学公式（$...$ 或 $$...$$）。
 *  用于决定是否按需懒加载 remark-math + rehype-katex + katex 样式（~100KB）。 */
function hasMath(text: string): boolean {
  return /\$\$[\s\S]*?\$\$/.test(text) || /(^|[^\\$])\$[^$\n]+?\$/.test(text);
}

/** Mermaid 图表渲染：把 ```mermaid 代码块渲染成 SVG，支持暗色主题 + 下载 */
function MermaidBlock({ code }: { code: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [svg, setSvg] = useState<string>("");

  const render = useCallback(() => {
    if (!ref.current) return;
    loadMermaid().then((mermaid) => {
      if (!ref.current) return;
      mermaid.initialize({
        startOnLoad: false,
        theme: isDarkTheme() ? "dark" : "default",
        securityLevel: "strict",
        flowchart: { useMaxWidth: true, htmlLabels: false },
        fontFamily: "inherit",
      });
      const id = "mermaid-" + (++mermaidSeq);
      mermaid.render(id, code).then(({ svg }: { svg: string }) => {
        if (ref.current) {
          ref.current.innerHTML = svg;
          setSvg(svg);
          setError(null);
        }
      }).catch((e: unknown) => {
        setError((e as { message?: string })?.message || "图表解析失败");
      });
    }).catch((e: unknown) => {
      setError((e as { message?: string })?.message || "mermaid 加载失败");
    });
  }, [code]);

  useEffect(() => {
    render();
    const observer = new MutationObserver(() => render());
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, [render]);

  const handleDownload = useCallback(() => {
    if (!svg) return;
    const blob = new Blob([svg], { type: "image/svg+xml" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "diagram.svg";
    a.click();
    URL.revokeObjectURL(url);
  }, [svg]);

  if (error) {
    return (
      <div className="mermaid-error" title={error}>
        ⚠ Mermaid 图表解析失败，显示源码
        <pre><code>{code}</code></pre>
      </div>
    );
  }
  return (
    <div className="mermaid-block">
      <div className="mermaid-actions">
        <button className="mermaid-download-btn" onClick={handleDownload} title="下载 SVG" disabled={!svg}>
          <Download size={12} /> 下载 SVG
        </button>
      </div>
      <div className="mermaid-wrap" ref={ref} />
    </div>
  );
}

/** components 提到模块级：避免每次渲染新建对象导致 ReactMarkdown 内部重渲染 */
const extractCodeText = (children: React.ReactNode): string => {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(extractCodeText).join("");
  if (children && typeof children === "object" && "props" in (children as any)) return extractCodeText((children as any).props?.children);
  return "";
};

/** 从 <code class="language-xxx"> 提取语言名 */
const extractLang = (children: React.ReactNode): string => {
  const walk = (node: React.ReactNode): string => {
    if (node && typeof node === "object" && "props" in (node as any)) {
      const cls = (node as any).props?.className;
      if (typeof cls === "string") {
        const m = /language-([\w+#.-]+)/i.exec(cls);
        if (m) return m[1];
      }
      return walk((node as any).props?.children);
    }
    if (Array.isArray(node)) {
      for (const n of node) {
        const r = walk(n);
        if (r) return r;
      }
    }
    return "";
  };
  return walk(children);
};

/** 代码块容器：右上角复制按钮，超过 30 行默认折叠 */
function CodeBlock({ children, className }: { children?: React.ReactNode; className?: string }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const codeText = extractCodeText(children);
  const lineCount = codeText ? codeText.split("\n").length : 0;
  const lang = extractLang(children) || extractLang(className);
  const needFold = lineCount > 30;

  const onCopy = useCallback(() => {
    if (!codeText) return;
    navigator.clipboard.writeText(codeText).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => {
      const ta = document.createElement("textarea");
      ta.value = codeText;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [codeText]);

  return (
    <div className={"code-block-wrap" + (needFold && !expanded ? " folded" : "")}>
      <div className="code-block-header">
        <span className="code-lang-label">{lang ? lang : "text"}</span>
        <span className="code-line-count">{lineCount} 行</span>
        <button
          className="code-copy-btn"
          onClick={onCopy}
          title={copied ? "已复制" : "复制代码"}
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre className={className} style={needFold && !expanded ? { maxHeight: 320, overflow: "hidden" } : undefined}>
        {children}
      </pre>
      {needFold && !expanded && (
        <button className="code-expand-btn" onClick={() => setExpanded(true)}>
          展开全部 {lineCount} 行 ▼
        </button>
      )}
      {needFold && expanded && (
        <button className="code-expand-btn" onClick={() => setExpanded(false)}>
          折叠 ▲
        </button>
      )}
    </div>
  );
}

const MarkdownComponents = {
  code: ({ inline, className, children }: { inline?: boolean; className?: string; children?: React.ReactNode }) => {
    const appMatch = /language-app/i.exec(className || "");
    if (!inline && appMatch) {
      const html = extractCodeText(children).replace(/\n$/, "");
      return <AppRenderer html={html} />;
    }
    const mermaidMatch = /language-mermaid/i.exec(className || "");
    if (!inline && mermaidMatch) {
      return <MermaidBlock code={extractCodeText(children)} />;
    }
    const rawText = extractCodeText(children);
    const isInlineCode = inline === true || (!className && !rawText.includes("\n"));
    if (isInlineCode) {
      const pathKind = looksLikeFilePath(rawText);
      if (pathKind) {
        const targetPath = normalizeLocalPath(rawText);
        return (
          <button
            type="button"
            className="md-file-chip"
            title={`点击在右侧工作台打开：${targetPath}`}
            onClick={(e) => {
              e.stopPropagation();
              useUi.getState().openFileInDock(targetPath);
            }}
          >
            {pathKind === "dir" ? <Folder size={11} className="md-file-chip-ic" /> : <FileText size={11} className="md-file-chip-ic" />}
            <code>{children}</code>
          </button>
        );
      }
    }
    return <code className={className}>{children}</code>;
  },
  pre: ({ children, className }: { children?: React.ReactNode; className?: string }) => {
    const lang = extractLang(children) || extractLang(className);
    if (/^(app|mermaid)$/i.test(lang)) {
      return <>{children}</>;
    }
    return <CodeBlock className={className}>{children}</CodeBlock>;
  },
  img: ({ src, alt }: { src?: string; alt?: string }) => {
    const openLightbox = useUi.getState().openLightbox;
    return (
      <img
        className="md-img"
        src={typeof src === "string" ? src : ""}
        alt={alt || ""}
        loading="lazy"
        onClick={() => src && openLightbox(String(src))}
      />
    );
  },
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
    if (isLocalFileHref(href)) {
      const targetPath = normalizeLocalPath(href!);
      return (
        <a
          href={href}
          className="md-file-link"
          title={`点击在右侧工作台打开：${targetPath}`}
          onClick={(e) => {
            e.preventDefault();
            useUi.getState().openFileInDock(targetPath);
          }}
        >
          <FileText size={12} className="md-file-link-ic" />
          <span>{children}</span>
        </a>
      );
    }
    return (
      <a href={href} target="_blank" rel="noreferrer">
        {children}
      </a>
    );
  },
};

/** 助手消息的 Markdown 渲染：GFM 表格/列表/代码块 + 语法高亮 + 图片点击放大 + 代码复制
 *  memo：text 不变时完全跳过解析（非流式消息、历史消息不重渲染）。
 *  性能（P1）：remark-math + rehype-katex + katex 样式（~100KB）仅在正文包含 $...$/$$...$$
 *  时才动态 import；不含数学公式的消息不加载 katex chunk。 */
export default memo(function MarkdownHeavy({ text }: { text: string }) {
  const needMath = hasMath(text);
  const [mathPlugins, setMathPlugins] = useState<[any, any] | null>(null);

  useEffect(() => {
    if (!needMath) {
      setMathPlugins(null);
      return;
    }
    let cancelled = false;
    Promise.all([
      import("remark-math"),
      import("rehype-katex"),
      import("katex/dist/katex.min.css"),
    ]).then(([rm, rk]) => {
      if (cancelled) return;
      setMathPlugins([(rm as any).default, (rk as any).default]);
    }).catch(() => {
      if (!cancelled) setMathPlugins(null);
    });
    return () => { cancelled = true; };
  }, [needMath]);

  const remarkPlugins = useMemo(
    () => (mathPlugins ? [remarkGfm, mathPlugins[0]] : [remarkGfm]),
    [mathPlugins],
  );
  const rehypePlugins = useMemo(
    () => (mathPlugins ? [mathPlugins[1], rehypeHighlight] : [rehypeHighlight]),
    [mathPlugins],
  );

  if (!text) return null;
  return (
    <ReactMarkdown
      remarkPlugins={remarkPlugins}
      rehypePlugins={rehypePlugins}
      components={MarkdownComponents}
    >
      {text}
    </ReactMarkdown>
  );
});

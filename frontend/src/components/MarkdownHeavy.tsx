import { memo, useState, useCallback, useEffect, useRef } from "react";
import mermaid from "mermaid";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";
import { useUi } from "../store/ui";
import { AppRenderer } from "./AppRenderer";
import { Copy, Check } from "../lib/icons";

/* mermaid 初始化：主题跟随页面，安全级别严格（不执行 HTML/脚本） */
mermaid.initialize({
  startOnLoad: false,
  theme: "default",
  securityLevel: "strict",
  flowchart: { useMaxWidth: true, htmlLabels: false },
  fontFamily: "inherit",
});

let mermaidSeq = 0;

/** Mermaid 图表渲染：把 ```mermaid 代码块渲染成 SVG */
function MermaidBlock({ code }: { code: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const id = "mermaid-" + (++mermaidSeq);
    mermaid.render(id, code).then(({ svg }) => {
      if (ref.current) {
        ref.current.innerHTML = svg;
        setError(null);
      }
    }).catch((e) => {
      setError(e?.message || "图表解析失败");
    });
  }, [code]);

  if (error) {
    return (
      <div className="mermaid-error" title={error}>
        ⚠ Mermaid 图表解析失败，显示源码
        <pre><code>{code}</code></pre>
      </div>
    );
  }
  return <div className="mermaid-wrap" ref={ref} />;
}

/** components 提到模块级：避免每次渲染新建对象导致 ReactMarkdown 内部重渲染 */
const extractCodeText = (children: React.ReactNode): string => {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(extractCodeText).join("");
  return "";
};

/** 代码块容器：右上角复制按钮，超过 30 行默认折叠 */
function CodeBlock({ children, className }: { children?: React.ReactNode; className?: string }) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const codeText = extractCodeText(children);
  const lineCount = codeText ? codeText.split("\n").length : 0;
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
    return <code className={className}>{children}</code>;
  },
  pre: ({ children, className }: { children?: React.ReactNode; className?: string }) => (
    <CodeBlock className={className}>{children}</CodeBlock>
  ),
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
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => (
    <a href={href} target="_blank" rel="noreferrer">
      {children}
    </a>
  ),
};

/** 助手消息的 Markdown 渲染：GFM 表格/列表/代码块 + 图片点击放大 + 代码复制
 *  memo：text 不变时完全跳过解析（非流式消息、历史消息不重渲染） */
export default memo(function MarkdownHeavy({ text }: { text: string }) {
  if (!text) return null;
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeKatex]} components={MarkdownComponents}>
      {text}
    </ReactMarkdown>
  );
});

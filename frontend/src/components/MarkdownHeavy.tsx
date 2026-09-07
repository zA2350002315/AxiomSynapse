import { memo, useState, useCallback } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useUi } from "../store/ui";
import { AppRenderer } from "./AppRenderer";
import { Copy, Check } from "../lib/icons";

/** components 提到模块级：避免每次渲染新建对象导致 ReactMarkdown 内部重渲染 */
const extractCodeText = (children: React.ReactNode): string => {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(extractCodeText).join("");
  return "";
};

/** 代码块容器：右上角复制按钮，点击复制全部代码，1.5s 反馈 */
function CodeBlock({ children, className }: { children?: React.ReactNode; className?: string }) {
  const [copied, setCopied] = useState(false);
  const codeText = extractCodeText(children);

  const onCopy = useCallback(() => {
    if (!codeText) return;
    navigator.clipboard.writeText(codeText).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }).catch(() => {
      // 降级：选中文本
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
    <div className="code-block-wrap">
      <button
        className="code-copy-btn"
        onClick={onCopy}
        title={copied ? "已复制" : "复制代码"}
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
        {copied ? "已复制" : "复制"}
      </button>
      <pre className={className}>{children}</pre>
    </div>
  );
}

const MarkdownComponents = {
  code: ({ inline, className, children }: { inline?: boolean; className?: string; children?: React.ReactNode }) => {
    const match = /language-app/i.exec(className || "");
    if (!inline && match) {
      const html = extractCodeText(children).replace(/\n$/, "");
      return <AppRenderer html={html} />;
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
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={MarkdownComponents}>
      {text}
    </ReactMarkdown>
  );
});

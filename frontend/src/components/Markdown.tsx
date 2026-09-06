import { memo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useUi } from "../store/ui";
import { AppRenderer } from "./AppRenderer";

/** components 提到模块级：避免每次渲染新建对象导致 ReactMarkdown 内部重渲染 */
const extractCodeText = (children: React.ReactNode): string => {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(extractCodeText).join("");
  return "";
};

const MarkdownComponents = {
  code: ({ inline, className, children }: { inline?: boolean; className?: string; children?: React.ReactNode }) => {
    const match = /language-app/i.exec(className || "");
    if (!inline && match) {
      const html = extractCodeText(children).replace(/\n$/, "");
      return <AppRenderer html={html} />;
    }
    return <code className={className}>{children}</code>;
  },
  img: ({ src, alt }: { src?: string; alt?: string }) => {
    // 用闭包拿 store，避免组件 props 依赖 openLightbox 导致 memo 失效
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

/** 助手消息的 Markdown 渲染：GFM 表格/列表/代码块 + 图片点击放大
 *  memo：text 不变时完全跳过解析（非流式消息、历史消息不重渲染） */
export default memo(function Markdown({ text }: { text: string }) {
  if (!text) return null;
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={MarkdownComponents}>
      {text}
    </ReactMarkdown>
  );
});

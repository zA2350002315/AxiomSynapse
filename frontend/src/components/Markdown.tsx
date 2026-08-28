import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useUi } from "../store/ui";

/** 助手消息的 Markdown 渲染：GFM 表格/列表/代码块 + 图片点击放大 */
export default function Markdown({ text }: { text: string }) {
  const openLightbox = useUi((s) => s.openLightbox);
  if (!text) return null;
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        // 生图工具返回的 /generated/... 或 http(s) 图片：点击放大
        img: ({ src, alt }) => (
          <img
            className="md-img"
            src={typeof src === "string" ? src : ""}
            alt={alt || ""}
            loading="lazy"
            onClick={() => src && openLightbox(String(src))}
          />
        ),
        a: ({ href, children }) => (
          <a href={href} target="_blank" rel="noreferrer">
            {children}
          </a>
        ),
      }}
    >
      {text}
    </ReactMarkdown>
  );
}

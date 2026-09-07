import { lazy, Suspense, memo } from "react";

/**
 * Markdown 懒加载包装器：
 * - react-markdown + remark-gfm 共 158KB，首屏不需要（用户消息是纯文本）
 * - 第一条 assistant 消息触发时才下载 chunk，之后缓存复用
 * - 加载中回退纯文本（保留换行），无布局跳动
 */
const MarkdownHeavy = lazy(() => import("./MarkdownHeavy"));

function PlainTextFallback({ text }: { text: string }) {
  return (
    <div style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{text}</div>
  );
}

export default memo(function Markdown({ text }: { text: string }) {
  if (!text) return null;
  return (
    <Suspense fallback={<PlainTextFallback text={text} />}>
      <MarkdownHeavy text={text} />
    </Suspense>
  );
});

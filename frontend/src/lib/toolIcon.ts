/** 工具名 → 图标 / 配色类（沿用旧 markdown.js 的分类规则） */
export function toolIcon(name?: string): { ic: string; cls: string } {
  if (!name) return { ic: "⚙", cls: "" };
  if (name.startsWith("delegate")) return { ic: "🤖", cls: "c-worker" }; // 多 Agent 委派
  if (name.startsWith("tavily")) return { ic: "🔍", cls: "c-search" };
  if (name.startsWith("browser")) return { ic: "🌐", cls: "c-browser" };
  if (name.startsWith("http")) return { ic: "🔗", cls: "c-http" };
  if (name.startsWith("db_")) return { ic: "🗄", cls: "c-db" };
  if (
    name.includes("github") ||
    name.includes("repository") ||
    name.includes("issue") ||
    name.includes("pull") ||
    name.includes("create_or_update")
  )
    return { ic: "🐙", cls: "c-git" };
  if (
    name.includes("directory") ||
    name.includes("file") ||
    name.includes("read") ||
    name.includes("write") ||
    name.includes("search_") ||
    name.includes("move") ||
    name.includes("rename") ||
    name.includes("delete")
  )
    return { ic: "📁", cls: "c-fs" };
  return { ic: "⚙", cls: "" };
}

/** 附件类型 → 图标 */
export const ATTACH_ICON: Record<string, string> = {
  text: "📄",
  office: "📊",
  pdf: "📕",
  image: "🖼",
  binary: "🗂",
};

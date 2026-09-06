/* 会话标签预设：颜色 + 名称，用于侧栏会话分组与视觉区分 */

export interface SessionTag {
  key: string;
  label: string;
  color: string;
}

export const SESSION_TAGS: SessionTag[] = [
  { key: "work", label: "工作", color: "#3b82f6" },
  { key: "study", label: "学习", color: "#22c55e" },
  { key: "personal", label: "个人", color: "#a855f7" },
  { key: "important", label: "重要", color: "#ef4444" },
  { key: "todo", label: "待办", color: "#f97316" },
  { key: "other", label: "其他", color: "#6b7280" },
];

export function getTag(key?: string): SessionTag | null {
  if (!key) return null;
  return SESSION_TAGS.find((t) => t.key === key) ?? null;
}

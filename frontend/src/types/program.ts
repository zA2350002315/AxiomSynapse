
export interface PlanStep {
  goal: string;
  expect_tools?: string[];
  done?: boolean;
}

export interface LongTask {
  id: string;
  title: string;
  goal?: string;
  plan: string[];
  done_steps: number;
  status: "running" | "paused" | "done" | string;
  last_note?: string;
  updated_at: number;
}

export interface MemoryItem {
  id: number;
  kind: MemoryKind | string;
  content: string;
  score: number;
  hit_count: number;
  source?: "user" | "agent" | "tool";
  status?: "active" | "pending" | "conflict" | "retracted";
  evidence?: string | null;
  importance?: number;
  mood?: string | null;
  superseded_by?: number | null;
  conflict_with?: number | null;
  created_at?: number;
  last_used?: number;
  created?: string;
}

export interface Artifact {
  id: string;
  thread_id: string;
  type: ArtifactType;
  /** 中文大类标签（图片 / 文档 / 代码 / 其他） */
  type_label: string;
  /** 展示名：图片=URL 尾名，文件=文件名，代码=语言+行数 */
  name: string;
  /** 图片=可直链 URL，文件=本地绝对路径，代码=空 */
  uri: string;
  /** unix 时间戳（秒，REAL） */
  created_at: number;
  /** 来源工具名（如 image_gen / write_file） */
  source: string;
  /** 产生该产物的子 Agent 名（若有） */
  agent: string;
  meta?: ArtifactMeta;
}

export interface ArtifactsResponse {
  items: Artifact[];
  categories: ArtifactCategory[];
  /** 去重后的 thread_id 列表（供会话分组筛选） */
  threads: string[];
}

/** MCP 连接器条目（GET /api/mcp） */

export type MemoryKind = "preference" | "fact" | "skill" | "todo" | "lesson";

export interface ArtifactMeta {
  tool?: string;
  size?: number;
  ext?: string;
  lang?: string;
  snippet?: string;
  [k: string]: unknown;
}

export type ArtifactType = "image" | "file" | "code" | "app" | "text";

export interface ArtifactCategory {
  type: string;
  label: string;
  count: number;
}


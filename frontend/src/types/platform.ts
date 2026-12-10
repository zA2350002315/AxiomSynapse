/* ================= RAG 知识库 ================= */

/** RAG 文档对象 */
export interface RagDocument {
  /** 文档 ID */
  id: string;
  /** 文件名 */
  filename: string;
  /** 文件大小（字节） */
  size: number;
  /** 文件类型（如 .pdf/.txt/.md） */
  type: string;
  /** 上传时间（ISO 格式） */
  uploaded_at: string;
  /** 状态：pending/indexing/ready/error */
  status: string;
  /** 向量分块数量 */
  chunk_count: number;
  /** 文本内容长度 */
  content_length: number;
  /** 额外元数据 */
  metadata?: Record<string, unknown>;
}

/** RAG 文档分块 */
export interface RagChunk {
  id: string;
  text: string;
  metadata?: Record<string, unknown>;
}

/** RAG 文档列表响应 */
export interface RagDocumentsResponse {
  /** 文档列表 */
  documents: RagDocument[];
  /** 文档总数 */
  total: number;
  /** 向量分块总数 */
  total_chunks: number;
  /** 向量存储后端类型 */
  backend: string;
}

/** RAG 文档详情响应 */
export interface RagDocumentDetailResponse {
  document: RagDocument;
  chunks: RagChunk[];
  chunk_count: number;
}

/** RAG 搜索结果条目 */
export interface RagSearchResult {
  content: string;
  score?: number;
  metadata?: Record<string, unknown>;
  id?: string;
}

/** RAG 搜索响应 */
export interface RagSearchResponse {
  query: string;
  results: RagSearchResult[];
  count: number;
}

/** RAG 添加纯文本文档响应 */
export interface RagAddResponse {
  ok: boolean;
  ids: string[];
}

/** RAG 文件上传响应 */
export interface RagUploadResponse {
  ok: boolean;
  doc_id: string;
  filename: string;
  size: number;
  chunk_count: number;
}

/** RAG 删除文档响应 */
export interface RagDeleteResponse {
  ok: boolean;
  deleted: string;
}

/** RAG 重新向量化响应 */
export interface RagReindexResponse {
  ok: boolean;
  doc_id: string;
  chunk_count: number;
}

// ==================== 插件管理（新系统） ====================

export interface ManagerPlugin {
  name: string;
  version: string;
  enabled: boolean;
  loaded: boolean;
  description: string;
}

export interface ManagerPluginsResponse {
  plugins: ManagerPlugin[];
  count: number;
}

export interface ManagerPluginActionResponse {
  ok: boolean;
  name: string;
}
// ==================== 评估框架 ====================

export interface EvalDataset {
  name: string;
  path: string;
  size: number;
}

export interface EvalDatasetsResponse {
  datasets: EvalDataset[];
  count: number;
  note?: string;
}

export interface EvalReportFile {
  name: string;
  path: string;
  size: number;
}

export interface EvalReportsResponse {
  reports: EvalReportFile[];
  count: number;
}

export interface EvalScoreResult {
  score: number;
  scores: Record<string, number>;
  feedback: string;
  scorer: string;
}

export interface EvalResultItem {
  sample_id: string;
  input: string;
  output: string;
  expected_output: string;
  error: string | null;
  latency: number;
  steps: number;
  tokens: number;
  cost: number;
  tools_used: Record<string, unknown>[];
  score: EvalScoreResult | null;
  metadata: Record<string, unknown>;
}

export interface EvalMetrics {
  total_samples: number;
  accuracy: number;
  tool_call_success_rate: number;
  avg_steps: number;
  avg_latency: number;
  avg_tokens: number;
  avg_cost: number;
  error_rate: number;
  details: Record<string, unknown>;
}

export interface EvalReport {
  dataset_name: string;
  dataset_version: string;
  total_samples: number;
  completed_samples: number;
  failed_samples: number;
  duration: number;
  metrics: EvalMetrics;
  results: EvalResultItem[];
  config: Record<string, unknown>;
  started_at: number;
  finished_at: number;
}

export interface EvalRunRequest {
  /** 数据集名称（可选，默认示例数据集） */
  dataset_name?: string;
  /** 评分器类型：rule/llm/human，默认 rule */
  scorer_type?: string;
  /** 被评估 agent：real/echo，默认 real */
  agent_type?: string;
  /** 最大样本数（可选，默认全部） */
  max_samples?: number;
  /** 最大并发数，默认 4 */
  max_concurrent?: number;
}

export interface EvalRunResponse {
  ok: boolean;
  report: EvalReport;
  /** 报告保存路径 */
  saved_to?: string;
  /** 报告名称 */
  report_name?: string;
}

/* ================= API 密钥管理 ================= */

export interface ApiKey {
  /** 密钥 ID */
  id: string;
  /** 密钥名称 */
  name: string;
  /** 用户 ID */
  user_id: string;
  /** 密钥前缀（如 sk-xxxx） */
  key_prefix?: string;
  /** 创建时间 */
  created_at: string;
  /** 过期时间（可选） */
  expires_at?: string;
  /** 最后使用时间（可选） */
  last_used_at?: string;
  /** 速率限制（次/分钟） */
  rate_limit: number;
  /** 日限制（次/天） */
  daily_limit: number;
  /** 今日已用次数 */
  usage_today?: number;
  /** 状态：active/expired/revoked */
  status: string;
  /** 额外元数据 */
  metadata?: Record<string, unknown>;
}

export interface ApiKeysResponse {
  keys: ApiKey[];
  count: number;
}

export interface ApiKeyCreateRequest {
  /** 密钥名称（必填） */
  name: string;
  /** 用户 ID，默认 "default" */
  user_id?: string;
  /** 过期天数，不传=永不过期 */
  expires_in_days?: number;
  /** 速率限制（次/分钟），默认 100 */
  rate_limit?: number;
  /** 日限制（次/天），默认 10000 */
  daily_limit?: number;
  /** 额外元数据 */
  metadata?: Record<string, unknown>;
}

export interface ApiKeyCreateResponse {
  key_id: string;
  /** 明文密钥，仅此次返回！ */
  plaintext: string;
  key_info: ApiKey;
  warning: string;
}

export interface ApiKeyDeleteResponse {
  deleted: string;
}

export interface ApiKeyRotateResponse {
  old_key_id: string;
  new_key_id: string;
  /** 新明文密钥，仅此次返回 */
  new_plaintext: string;
  new_key_info: ApiKey;
  warning: string;
}

/* ================= 会话回放 ================= */

export interface ReplayMessage {
  /** 角色：user/assistant/system/tool */
  role: string;
  /** 消息内容 */
  content: string;
  /** 时间戳 */
  timestamp?: string;
  /** 工具调用 */
  tool_calls?: unknown[];
  /** 额外元数据 */
  metadata?: Record<string, unknown>;
}

export interface ReplaySession {
  /** 会话 ID */
  thread_id: string;
  /** 会话标题 */
  title?: string;
  /** 创建时间 */
  created_at: string;
  /** 最后更新时间 */
  updated_at?: string;
  /** 消息数量 */
  message_count?: number;
  /** 用户 ID */
  user_id?: string;
  /** 完整消息列表（仅详情接口返回） */
  messages?: ReplayMessage[];
  /** 额外元数据 */
  metadata?: Record<string, unknown>;
  /** 其他动态字段 */
  [key: string]: unknown;
}

export interface ReplayListResponse {
  sessions: ReplaySession[];
  /** 当前页数量 */
  count: number;
  /** 总数 */
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

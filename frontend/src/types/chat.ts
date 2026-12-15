import type { PlanStep } from "./program";

/** 后端统一响应格式：成功 {ok, request_id, data}，失败 {ok: false, error, error_code, message, request_id} */
export interface ApiResponse<T> {
  ok: boolean;
  request_id: string;
  data?: T;
  /** 错误消息（与 message 同义，兼容旧字段） */
  error?: string;
  /** 错误码（如 INVALID_PARAM / SERVICE_UNAVAILABLE / NETWORK_ERROR） */
  error_code?: string;
  /** 错误消息（新格式主字段） */
  message?: string;
}

/** /api/upload 返回的单个文件元数据 */
export interface UploadedFile {
  name: string;
  kind: "text" | "office" | "pdf" | "image" | "binary";
  size: number;
  path?: string;
  chars?: number;
}

/** 上传中占位（选中文件后、上传完成前显示在附件条，可取消） */
export interface PendingUpload {
  key: number;
  name: string;
  size: number;
}

export type ContentPart =
  | { type: "text"; text: string }
  | { type: "attachment"; file: UploadedFile };

/** 纯文本消息用 string；带附件时用 [text, attachment...] 数组 */
export type MsgContent = string | ContentPart[];

/** 一次工具调用（从 trace 的 node_end 事件提炼，落到消息的 meta 行） */
/** 待审批的工具调用（SSE pending 事件里的 tool_call） */
export interface PendingToolCall {
  action?: string;
  args?: Record<string, unknown>;
  [k: string]: unknown;
}

export interface ChatMessage {
  role: "user" | "assistant";
  /** 消息正文（前端必然有；空串 = 流式占位） */
  content: MsgContent;
  /** 前端生成的稳定 id（用于 React key，避免 index 复用导致 DOM 错位；不进 wire 消息） */
  id: string;

  /** 消息创建时间戳（前端生成，用于显示相对时间；不进 wire 消息） */
  ts?: number;
  pending?: boolean;
  approval_id?: string;
  taskClarification?: string;
  /** 审批已提交、正在续跑 */
  waiting?: boolean;
  /** token 流式写入中 */
  streaming?: boolean;
  tool_call?: PendingToolCall;
  tools?: ToolCallSummary[];
  execution_trace?: TraceEvent[];
  step_count?: number;
  degraded?: boolean;
  memories_used?: number;
  images?: string[];
  stopped?: boolean;
  /** 模型深度思考过程（推理模型的 reasoning，前端折叠展示） */
  thinking?: string[];
  /** 机制徽标：本轮命中的技能名 */
  skills_used?: string[];
  /** 机制徽标：本轮注入的自我改进规则条数 */
  /** 机制徽标：引擎提醒（拒绝纠正/行为核实等触发记录） */
  engine_warns?: string[];
  /** 用户反馈：点赞/点踩（同值再点取消；随会话持久化，toWireMessages 不带上） */
  fb?: "up" | "down";
  /** 执行计划（planner 产物，done 勾随轮次更新）——T5 计划卡片数据源 */
  /** 本轮用量/性能（本地与 API 同口径，消息底部状态标识） */
  total_tokens?: number;
  input_tokens?: number;
  cache_read_tokens?: number;
  cache_hit_rate?: number;
  duration_s?: number;
  plan?: PlanStep[];
  /** 程序复用执行结果（直接路由或显式运行） */
  program?: {
    id: string;
    version?: number;
    status: string;
    reused?: boolean;
    graduated?: boolean;
    fallback?: boolean;
    reason?: string;
  } | null;
  /** 本轮自动沉淀的可复用程序 */
  auto_program?: {
    id: string;
    version?: number;
    routed?: boolean;
    accepted?: boolean;
    steps?: number;
    params?: string[];
    capability?: string;
    note?: string;
  } | null;
}

export interface Session {
  title: string;
  messages: ChatMessage[];
  ts: number;
  /** 置顶收藏：置顶会话排在最前，不受时间排序影响 */
  pinned?: boolean;
  /** 会话标签（预设颜色分组） */
  tag?: string;
}

/** localStorage 持久化结构（沿用旧键 synapse_console_v2，老会话可无缝继承） */
export interface PersistedState {
  sessions: Record<string, Session>;
  active: string | null;
  settings: ConsoleSettings;
}

export type SseEvent =
  | { type: "token"; content: string }
  | { type: "token_reset" }
  /** 实时深度思考：reasoning delta 逐字帧（推理模型的 thinking 过程实时展开） */
  | { type: "reasoning"; content: string }
  /** 思考段重置：新一轮 LLM 生成的 reasoning 独立成段 */
  | { type: "reasoning_reset" }
  | { type: "pending"; tool_call?: PendingToolCall; approval_id?: string }
  | ({ type: "done"; reply?: string; stopped?: boolean } & TurnStats)
  | { type: "error"; error: string }
  /** 轨迹事件增量下发（随对话流推送，轨迹面板真·实时；400ms 轮询降级为兜底） */
  | { type: "trace"; events: TraceEvent[] };

/** 一轮完成后的公共统计字段（SseEvent done 与非流式 ChatJsonResponse 共用） */
export interface TurnStats {
  step_count?: number;
  degraded?: boolean;
  memories_used?: number;
  images?: string[];
  thinking_logs?: string[];
  skills_used?: string[];
  engine_warns?: string[];
  plan?: PlanStep[];
  total_tokens?: number;
  input_tokens?: number;
  cache_read_tokens?: number;
  cache_hit_rate?: number;
  duration_s?: number;
  program?: ChatMessage["program"];
  auto_program?: ChatMessage["auto_program"];
}

/** 非流式回退响应（旧端 / 降级） */
export interface ChatJsonResponse extends TurnStats {
  reply?: string;
  error?: string;
  approval_closed?: boolean;
  /** 后端 400 附带的修复指引（如「未指定模型…」→ 去模型配置页设置） */
  hint?: string;
  pending?: boolean;
  tool_call?: PendingToolCall;
  approval_id?: string;
}

export interface TraceTool {
  name: string;
  args?: unknown;
  ok?: boolean;
  error?: string;
  calls?: { name?: string; ok?: boolean; error?: string | null; result_preview?: string | null }[];
}

export interface TraceEvent {
  event: "run_start" | "node_start" | "node_end" | "run_end";
  ts: string;
  thread_id: string;
  node?: string;
  step?: number;
  status?: string;
  duration_ms?: number;
  usage?: TokenUsage;
  tool?: TraceTool;
  detail?: TraceDetail;
  /** 节点详情：LLM 输入预览 / 决策输出（可视化抽屉用） */
  input?: string;
  output?: string;
  /** 机制层异常计数（工具参数解析失败 / 拒绝 / 幻觉 / 循环等） */
  warns?: number;
  /** run_end 专属 */
  total_steps?: number;
  tokens?: {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    cache_hit_tokens?: number;
    cache_miss_tokens?: number;
  };
  /** 实际使用的模型 id（node_end 透传，优先于 UI 选中模型计费） */
  model?: string;
  error?: string;
}

/** 渲染用的一行轨迹（node_start + node_end 合并后的视图模型） */
export interface TraceRow {
  kind: "node";
  key: string;
  run: number;
  ts: string;
  node: string;
  step?: number;
  running: boolean;
  status?: string;
  dur?: number;
  usage?: TokenUsage;
  tool?: TraceTool;
  detail?: TraceDetail;
  input?: string;
  output?: string;
  warns?: number;
}

export interface TraceSep {
  kind: "sep";
  key: string;
  run: number;
  ts: string;
}

export interface TraceFin {
  kind: "fin";
  key: string;
  run: number;
  ok: boolean;
  total_steps?: number;
  duration_ms?: number;
  tokens?: TraceEvent["tokens"];
  /** 本轮估算成本（¥），由前端按当前模型单价计算 */
  costCny?: number | null;
  /** 本轮缓存命中输入 token 数（来自 usage.prompt_tokens_details.cached_tokens） */
  cached?: number;
  /** 本轮缓存命中率 0..1 */
  cacheHitRate?: number;
  /** 本轮是否按高峰档计费 */
  peak?: boolean;
  error?: string;
}

export type TraceItem = TraceRow | TraceSep | TraceFin;

export interface ToolCallSummary {
  name: string;
  args?: unknown;
  ok: boolean;
  dur: number;
}

export interface ConsoleSettings {
  model: string;
  groups: string[];
}

export interface TokenUsage {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  prompt_cache_hit_tokens?: number;
  prompt_tokens_details?: { cached_tokens?: number };
}

export interface TraceDetail {
  type?: string;
  steps?: Array<string | { goal?: string; tool?: string }>;
  context_compressed?: { dropped: number; summary_len: number };
  [k: string]: unknown;
}

export interface ToolInfo {
  name: string;
  source: string;
  description?: string;
  active?: boolean;
  sensitive?: boolean;
}


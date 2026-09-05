/* ================= 领域类型（与 app/server.py 的 JSON 契约一一对应） ================= */

/* ---------- 会话 / 消息 ---------- */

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
  content?: MsgContent;
  /** 等待人工审批的占位消息 */
  pending?: boolean;
  /** 审批已提交、正在续跑 */
  waiting?: boolean;
  /** token 流式写入中 */
  streaming?: boolean;
  tool_call?: PendingToolCall;
  tools?: ToolCallSummary[];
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
  /** A2A 委派转录：本回合触发的远程 Agent 协作对话（内联展开块渲染） */
  a2a_delegations?: A2aDelegation[];
  /** 用户反馈：点赞/点踩（同值再点取消；随会话持久化，toWireMessages 不带上） */
  fb?: "up" | "down";
  /** 执行计划（planner 产物，done 勾随轮次更新）——T5 计划卡片数据源 */
  plan?: PlanStep[];
}

export interface Session {
  title: string;
  messages: ChatMessage[];
  ts: number;
  /** 置顶收藏：置顶会话排在最前，不受时间排序影响 */
  pinned?: boolean;
}

/** localStorage 持久化结构（沿用旧键 synapse_console_v2，老会话可无缝继承） */
export interface PersistedState {
  sessions: Record<string, Session>;
  active: string | null;
  settings: ConsoleSettings;
}

/* ---------- SSE 事件 ---------- */

export type SseEvent =
  | { type: "token"; content: string }
  | { type: "token_reset" }
  /** 实时深度思考：reasoning delta 逐字帧（推理模型的 thinking 过程实时展开） */
  | { type: "reasoning"; content: string }
  /** 思考段重置：新一轮 LLM 生成的 reasoning 独立成段 */
  | { type: "reasoning_reset" }
  | { type: "pending"; tool_call?: PendingToolCall }
  | {
      type: "done";
      reply?: string;
      step_count?: number;
      degraded?: boolean;
      memories_used?: number;
      images?: string[];
      stopped?: boolean;
      thinking_logs?: string[];
      skills_used?: string[];
      engine_warns?: string[];
      plan?: PlanStep[];
      a2a_delegations?: A2aDelegation[];
    }
  | { type: "error"; error: string }
  /** 轨迹事件增量下发（随对话流推送，轨迹面板真·实时；400ms 轮询降级为兜底） */
  | { type: "trace"; events: TraceEvent[] };

/** 非流式回退响应（旧端 / 降级） */
export interface ChatJsonResponse {
  reply?: string;
  error?: string;
  /** 后端 400 附带的修复指引（如「未指定模型…」→ 去模型配置页设置） */
  hint?: string;
  pending?: boolean;
  tool_call?: PendingToolCall;
  step_count?: number;
  degraded?: boolean;
  memories_used?: number;
  images?: string[];
  thinking_logs?: string[];
  skills_used?: string[];
  engine_warns?: string[];
  plan?: PlanStep[];
  a2a_delegations?: A2aDelegation[];
}

/* ---------- 执行轨迹 ---------- */

export interface TraceTool {
  name: string;
  args?: unknown;
  ok?: boolean;
  error?: string;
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

/* ---------- 工具组 ---------- */

export interface ToolsResponse {
  tools: ToolInfo[];
  /** "all" = 全量注入；数组 = 白名单 */
  active_groups: "all" | string[];
}

/* ---------- 子 Agent ---------- */

export interface WorkerDef {
  id: string;
  name: string;
  prompt: string;
  tools: string[];
  model?: string;
  enabled?: boolean;
}

export interface WorkersResponse {
  workers: WorkerDef[];
  running: string[];
  available_tools: { name: string; desc: string }[];
}

/* ---------- 技能 ---------- */

export interface SkillMeta {
  name: string;
  description: string;
  dir?: string;
  lines: number;
  license?: string;
  compatibility?: string;
  metadata?: Record<string, string>;
  allowed_tools?: string;
  files?: string[];
  trust?: "local" | "thirdparty";
  source?: string;
  usage?: { hits?: number; last_used?: number; created?: number };
}

/* ---------------- 自我改进规则 ---------------- */
export interface RuleMeta {
  error_type: string;
  text: string;
  created?: number;
  last_hit?: number;
  hits?: number;
}

export interface SkillDetail extends SkillMeta {
  body: string;
  error?: string;
}

/* ---------- 模型配置（「连接」范式：provider + models，api_key 直存） ---------- */

export interface ProviderDef {
  id?: string;
  name?: string;
  base_url?: string;
  env_key?: string;
  /** 直存 API Key（连接范式，单操作员部署） */
  api_key?: string;
  wire_api?: "chat" | "responses" | "anthropic";
}

/** 一次「连接」提交：Base URL + Key + 自动发现/手动勾选的模型列表 */
export interface ConnectionDef {
  id: string;
  name?: string;
  base_url: string;
  api_key?: string;
  env_key?: string;
  wire_api?: "chat" | "responses" | "anthropic";
  models: string[];
}

export interface ModelsConfig {
  providers: Record<string, ProviderDef>;
  models: CustomModelDef[];
  default_model?: string;
  default_image_model?: string; // 生图模型与 chat 统一管理：purpose:image 条目同列，默认生图模型同文件标注
}

/* ---------- 运行时设置 ---------- */

export type HitlMode = "default" | "full" | "strict";

export interface RuntimeSettings {
  max_steps?: number;
  hitl_mode?: HitlMode;
  workdir?: string;
  max_context_tokens?: number;
  error?: string;
}

/* ---------- 生图后端 ---------- */

export interface ImageBackend {
  id?: string;
  name?: string;
  backend: "openrouter" | "comfyui";
  base_url?: string;
  model?: string;
  env_key?: string;
  checkpoint?: string;
}

export interface ImageConfig {
  backends: Record<string, ImageBackend>;
  default: string | null;
}

/* ---------- 定时任务（automation） ---------- */

export interface Automation {
  id: number;
  name: string;
  prompt: string;
  /** "every:<N>m|<N>h" 或 "daily:HH:MM" */
  schedule: string;
  enabled: number;
  created_at?: number;
  last_run?: number | null;
  next_run?: number | null;
  last_status?: string | null;
  last_result?: string | null;
}

export interface AutomationList {
  automations: Automation[];
}

/* ===== Agent 即编译器：程序注册表 / 摊销曲线 ===== */

export interface ProgramSummary {
  id: string;
  version: number;
  nodes: number;
  match_keywords: string[];
  match_regex: string | null;
  has_acceptance: boolean;
  /** 是否参与自动路由（false = 已下线，保留注册仅 @program 显式直呼） */
  routed: boolean;
  /** 运行期真跑验证过的持久证据（auto-compile 通道） */
  run_verified: boolean;
  /** 工件是否已落盘 programs/<id>.json（重启后仍会恢复） */
  persisted: boolean;
  task_description: string;
}

/** get action：完整工件详情 */
export interface ProgramDetail {
  id: string;
  artifact: {
    schema_version?: string;
    id: string;
    version: number;
    task?: { description?: string };
    nodes: {
      id: string;
      kind: string;
      tool?: string | null;
      prompt?: string | null;
      tier?: string | null;
      retry?: number;
    }[];
    edges?: [string, string][];
    acceptance?: { tests: string[]; pass_n?: number };
    provenance?: {
      compiled_by: string;
      source_task?: string | null;
      trace_ref?: string | null;
      run_verified?: boolean;
    };
    match?: { keywords: string[]; regex?: string | null; priority?: number } | null;
  };
}

export interface AmortizeCurve {
  program_id: string;
  compile_cost: number;
  compile_ms: number | null;
  loop_per_run_est: number;
  baseline_estimated: boolean;
  recorded_program_runs: number;
  recorded_loop_runs: number;
  program_cumulative: number[];
  loop_cumulative: number[];
  crossover_run: number | null;
}

/** 单次运行探针：loop baseline / program run 的同构返回（_run_impl 结果子集） */
export interface RunProbeResult {
  reply: string;
  step_count: number;
  total_tokens: number;
  input_tokens: number;
  cache_read_tokens?: number;
  cache_hit_rate?: number;
  tools_used: string[];
  tool_calls: { name: string; ok: boolean; error: string | null }[];
}

/** A/B 演示台状态：同任务 loop vs 程序 并排跑 */
export interface AbBenchState {
  pid: string;
  phase: "idle" | "baseline" | "run" | "curve" | "done" | "error";
  loop: RunProbeResult | null;
  prog: RunProbeResult | null;
  curve: AmortizeCurve | null;
  loopMs: number | null;
  progMs: number | null;
  err?: string;
}

/* ===== 执行计划（planner 产物，随 done 事件透出） ===== */

export interface PlanStep {
  goal: string;
  expect_tools?: string[];
  done?: boolean;
}

/* ---------- 长程任务 ---------- */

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

/* ---------- 记忆 ---------- */



export interface MemoryItem {
  id: number;
  kind: MemoryKind | string;
  content: string;
  score: number;
  hit_count: number;
  source?: "user" | "agent" | "tool";
  status?: "active" | "pending" | "conflict" | "retracted";
  evidence?: string | null;
  created?: string;
}


/* ---------- A2A ---------- */

export interface A2aCard {
  skills?: unknown[];
  protocolVersion?: string;
  supportedInterfaces?: { protocolVersion?: string }[];
}

export interface A2aAgent {
  id: string;
  name?: string;
  card_url?: string;
  card?: A2aCard;
}

export interface A2aResponse {
  agents: A2aAgent[];
  count: number;
  self_id: string;
  /** 本机 A2A 是否启用（服务端已挂载 /a2a 与 /.well-known/agent-card.json） */
  enabled?: boolean;
  /** 本机 AgentCard 发现地址（供对端登记本端） */
  agent_card_url?: string;
  /** 本机 A2A JSON-RPC 接收端点（对端 SendMessage 目标） */
  a2a_endpoint?: string;
  /** 协议版本（A2A 1.0） */
  protocol_version?: string;
  /** 是否已配置 SA_A2A_TOKEN（影响对外鉴权与出站 Bearer） */
  token_configured?: boolean;
}

/* ---------- A2A 委派转录（UI 内联展开块） ---------- */

/** 远程 Agent 会话中的单条消息（来自对方 state.messages，已 JSON 安全化） */
export interface A2aTranscriptMsg {
  role: string;
  content?: string | unknown;
  /** assistant 消息可能携带的工具调用意图 */
  tool_calls?: { name?: string; args?: unknown }[];
  /** tool 消息的工具名 */
  name?: string;
  tool_call_id?: string;
  [k: string]: unknown;
}

/** 一次委派转录：对方 Agent 的完整协作对话，含委派任务与最终回复 */
export interface A2aDelegation {
  id: string;
  /** 对方 agent 引用（id 或 URL） */
  peer: string;
  agent_ref?: string;
  /** 委派给对方的原始任务文本 */
  task?: string;
  /** 对方最终回复（已含在气泡正文，此处冗余保存便于展开块独立展示） */
  reply?: string;
  /** 对方的会话消息流（user / assistant / tool 交错） */
  transcript: A2aTranscriptMsg[];
}

/* ---------- A2A 收件箱（别的智能体发来的消息） ---------- */
export interface A2aInboxItem {
  id: string;
  /** 时间戳（秒） */
  ts: number;
  /** 发件人显示名 */
  sender: string;
  /** 发件人 id（通常为对端 host:port 或 agent 名） */
  sender_id?: string;
  /** 入站消息正文（对端 SendMessage 的纯文本） */
  content: string;
  /** 本端为这次入站新建的会话 id（a2a-<uuid>），可跳转查看完整对话 */
  thread_id: string;
  /** 是否已读 */
  read: boolean;
}
export interface A2aInboxResponse {
  items: A2aInboxItem[];
  /** 未读数（徽标用） */
  unread: number;
  count: number;
}

/* ---------- 目录浏览 ---------- */

export interface BrowseResponse {
  path: string;
  parent?: string;
  dirs: string[];
  is_root?: boolean;
  error?: string;
}

/* ---------- 产物登记册（Artifact Registry） ---------- */

/** 产物 meta 负载：依类型不同而不同
 *  image -> { tool }
 *  file  -> { size, ext }
 *  code  -> { lang, snippet } */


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
export interface McpServerInfo {
  name: string;
  adapter: string;
  kind: string;
  transport: string;
  enabled: boolean;
  live: boolean;
  description: string;
  tools: string[];
  include_tools: string[];
}

/** 市场条目（GET /api/market） */
export interface MarketItem {
  id: string;
  title?: string;
  description?: string;
  source?: string;
  registryType?: string;
  identifier?: string;
  transport?: string;
  env_keys?: string[];
  args?: string[];
  installed?: boolean;
}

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

export interface CustomModelDef {
  id: string;
  label?: string;
  provider: string;
  model: string;
  /** chat=对话 / image=生图；分组展示时用于区分「连接」与生图后端 */
  purpose?: string;
  max_tokens?: number;
  temperature?: number;
}

export type MemoryKind = "preference" | "fact" | "skill" | "todo" | "lesson";

export interface ArtifactMeta {
  tool?: string;
  size?: number;
  ext?: string;
  lang?: string;
  snippet?: string;
  [k: string]: unknown;
}

export type ArtifactType = "image" | "file" | "code" | "text";

export interface ArtifactCategory {
  type: string;
  label: string;
  count: number;
}

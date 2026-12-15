
export interface ProgramSummary {
  id: string;
  version: number;
  nodes: number;
  match_keywords: string[];
  match_regex: string | null;
  has_acceptance: boolean;
  has_machine_acceptance?: boolean;
  /** 是否参与自动路由（false = 已下线，保留注册仅 @program 显式直呼） */
  routed: boolean;
  /** 自动收录但缺少通过的机器验收，当前不参与自动路由 */
  automatic_candidate?: boolean;
  /** 是否可自动提取参数化 input_schema 供主循环智能传参调用 */
  can_parameterize?: boolean;
  /** 运行期真跑验证过的持久证据（auto-compile 通道） */
  run_verified: boolean;
  /** 工件是否已落盘 programs/<id>.json（重启后仍会恢复） */
  persisted: boolean;
  task_description: string;
  source_thread?: string | null;
  invalid_reason?: string | null;
  match_exact?: string | null;
  capability: string;
  preconditions: string[];
  outputs: string[];
  side_effects: string[];
  feedback: {
    business: {
      verified: number;
      failed: number;
      runs: number;
      success_rate: number | null;
      sample_sufficient: boolean;
    };
    structure: {
      verified: number;
      failed: number;
      runs: number;
      success_rate: number | null;
      sample_sufficient: boolean;
    };
  };
  performance?: {
    runs: number;
    verified_runs: number;
    avg_latency_ms: number | null;
    sample_sufficient: boolean;
  };
  input_schema?: { type?: string; properties?: Record<string, unknown>; required?: string[] };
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
      args?: Record<string, unknown>;
      prompt?: string | null;
      system?: string | null;
      template?: string | null;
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


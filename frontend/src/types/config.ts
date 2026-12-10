import type { ToolInfo } from "./chat";

export interface ToolsResponse {
  tools: ToolInfo[];
  /** 工具总数（后端返回，用于面板标题展示） */
  total: number;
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
  created?: string;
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
  allow_edit?: boolean;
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
  tool_lock_tier?: "weak" | "medium" | "strict";
  tool_lock_thresholds?: { failure_n: number; repeat_n: number; semantic_n: number; tier: string };
  tool_lock_presets?: Record<string, { failure_n: number; repeat_n: number; semantic_n: number }>;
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


export interface CustomModelDef {
  id: string;
  label?: string;
  provider: string;
  model: string;
  /** chat=对话 / image=生图；分组展示时用于区分「连接」与生图后端 */
  purpose?: string;
  max_tokens?: number;
  temperature?: number;
  context_window?: number | null;
  context_ratio?: number | null;
  detected_context_window?: number | null;
  effective_context_tokens?: number;
}


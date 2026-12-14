import { useUi } from "../../store/ui";
import type {
  ConnectionDef,
  ImageBackend,
  ImageConfig,
  ModelsConfig,
  RuntimeSettings,
  ToolsResponse,
} from "../../types";
import { delJson, getJson, invalidateCache, memoGet, postJson, safeGet } from "./client";

/* ---------------- 工具组 ---------------- */

export const fetchTools = () =>
  memoGet<ToolsResponse>("/api/tools", { tools: [], total: 0, active_groups: "all" });

/** groups=null 表示放开全部工具组；数组则是白名单 */
export const pushGroups = (groups: string[] | null) =>
  postJson<{ active_groups: "all" | string[] }>("/api/groups", { groups }).then((r) => { invalidateCache("/api/tools"); return r; });

/* ---------------- 模型 ---------------- */

export const fetchModels = () => memoGet<{ models: string[] }>("/api/models", { models: [] }, 30000);

export const fetchModelsConfig = () =>
  getJson<ModelsConfig>("/api/models-config");

/** 建立/更新一个「连接」（provider + 其 chat 模型，即时重注册进路由器） */
export const saveConnection = (connection: ConnectionDef) =>
  postJson<ModelsConfig>("/api/models-config", { connection }).then((r) => { invalidateCache("/api/models-config"); return r; });

/** 设置默认模型 */
export const saveDefaultModel = (default_model: string) =>
  postJson<ModelsConfig>("/api/models-config", { default_model }).then((r) => { invalidateCache("/api/models-config"); return r; });

export const saveModelContext = (id: string, context_window: number | null, context_ratio: number | null) =>
  postJson<ModelsConfig>("/api/models-config", { model: { id, context_window, context_ratio } }).then((r) => { invalidateCache("/api/models-config"); return r; });

/** WorkBuddy 式快速添加单模型（URL + Key + 模型名，provider 按 host 自动生成） */
export const saveQuickModel = (model: {
  id: string;
  base_url: string;
  api_key?: string;
  model: string;
  label?: string;
  wire_api?: "chat" | "responses" | "anthropic";
  env_key?: string;
}) => postJson<ModelsConfig>("/api/models-config", { model }).then((r) => { invalidateCache("/api/models-config"); return r; });

/** 删除一个「连接」（仅删 chat 模型，保留生图后端） */
export const deleteConnection = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/models-config?kind=connection&id=${encodeURIComponent(id)}`).then((r) => { invalidateCache("/api/models-config"); return r; });

/** 删除单个模型条目（平铺列表用） */
export const deleteModel = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/models-config?kind=model&id=${encodeURIComponent(id)}`).then((r) => { invalidateCache("/api/models-config"); return r; });

/** 调 /v1/models 自动发现模型列表（body={url,key}） */
export const discoverModels = (url: string, key: string) =>
  postJson<{ ok?: boolean; models: string[] }>("/api/models/discover", { url, key });

/** 保存连接/模型前的最小 chat 实测（fail-closed：ok=false 时阻断保存） */
export const testConnection = (p: {
  url: string;
  key?: string;
  model?: string;
  wire_api?: string;
}) =>
  postJson<{ ok: boolean; model?: string | null; latency_ms?: number; error?: string }>(
    "/api/models/test",
    p,
  );

/* ---------------- 运行时设置（步数 / HITL / 工作目录） ---------------- */

export const fetchSettings = async () => {
  const previousWorkdir = useUi.getState().workdir;
  const settings = await getJson<RuntimeSettings>("/api/settings");
  if (useUi.getState().workdir === previousWorkdir) {
    useUi.setState({ workdir: settings.workdir || "" });
  }
  return settings;
};

export const saveSettings = (patch: Partial<RuntimeSettings>) =>
  postJson<RuntimeSettings>("/api/settings", patch).then((r) => {
    useUi.setState({ workdir: r.workdir || "" });
    return r;
  });

/* ---------------- 上下文统计 ---------------- */

export interface ContextStats {
  thread_id: string;
  budget: number;
  current_tokens: number;
  usage_pct: number;
  message_count: number;
  compress_count: number;
  last_compress: { dropped: number; summary_len: number; before_tokens: number; after_tokens: number } | null;
  compress_history: Array<{
    ts: number; before_tokens: number; after_tokens: number;
    dropped_msgs: number; summary_len: number; compress_count: number;
  }>;
  near_budget: boolean;
}

export const getContextStats = (threadId: string, model = "") =>
  safeGet<ContextStats>(`/api/context/stats?thread_id=${encodeURIComponent(threadId)}&model=${encodeURIComponent(model)}`, {
    thread_id: threadId, budget: 60000, current_tokens: 0, usage_pct: 0,
    message_count: 0, compress_count: 0, last_compress: null,
    compress_history: [], near_budget: false,
  });


/* ---------------- 生图后端 ---------------- */

export const fetchImageConfig = () =>
  safeGet<ImageConfig>("/api/image-config", { backends: {}, default: null });

export const saveImageBackend = (backend: ImageBackend) =>
  postJson<ImageConfig>("/api/image-config", { backend });

export const setImageDefault = (id: string) =>
  postJson<ImageConfig>("/api/image-config", { default: id });

export const deleteImageBackend = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/image-config?id=${encodeURIComponent(id)}`);


/* ================= 第三方服务 key ================= */
export interface ServiceKeyDef {
  id: string;
  label: string;
  desc: string;
  env_key: string;
  configured: boolean;
}

export const fetchServiceKeys = () =>
  getJson<{ services: ServiceKeyDef[] }>("/api/service-keys").then((r) => r.services || []);

export const saveServiceKey = (name: string, key: string) =>
  postJson<{ name: string; configured: boolean }>("/api/service-keys", { name, key });

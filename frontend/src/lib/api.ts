/* ================= REST 客户端：与 app/server.py 的端点一一对应 =================
   全部走相对路径 —— 开发期由 vite proxy 转发到 127.0.0.1:8765，
   生产期构建产物由同一个 python 服务托管，同源直连。                            */

import { useUi } from "../store/ui";
import type {
  A2aResponse,
  A2aInboxResponse,
  BrowseResponse,
  ChatMessage,
  ConnectionDef,
  AutomationList,
  ImageBackend,
  ImageConfig,
  LongTask,
  MemoryItem,
  McpServerInfo,
  MarketItem,
  ModelsConfig,
  MsgContent,
  RuntimeSettings,
  SkillDetail,
  SkillMeta,
  ToolsResponse,
  TraceEvent,
  UploadedFile,
  WorkerDef,
  WorkersResponse,
  ArtifactsResponse,
  RagDocumentsResponse,
  RagSearchResponse,
  RagAddResponse,
  RagUploadResponse,
  RagDeleteResponse,
  RagReindexResponse,
  ProgramSummary,
  OrchestrationAgentsResponse,
  OrchestrationModesResponse,
  OrchestrationRunResponse,
  ManagerPluginsResponse,
  ManagerPluginActionResponse,
  EvalDatasetsResponse,
  EvalReportsResponse,
  EvalRunRequest,
  EvalRunResponse,
  ApiKeysResponse,
  ApiKeyCreateRequest,
  ApiKeyCreateResponse,
  ApiKeyDeleteResponse,
  ApiKeyRotateResponse,
  ReplayListResponse,
  ReplaySession,
} from "../types";

/** 把技术错误信息转成人话（C 端用户友好） */
export function friendlyError(err: unknown): string {
  const msg = err instanceof Error ? err.message : String(err ?? '');
  const lower = msg.toLowerCase();
  if (lower.includes('failed to fetch') || lower.includes('networkerror') || lower.includes('load failed')) {
    return '无法连接到后端服务，请确认服务已启动';
  }
  if (lower.includes('timeout') || lower.includes('408') || lower.includes('504')) {
    return '请求超时，请稍后重试';
  }
  if (lower.includes('401') || lower.includes('unauthorized')) {
    return '登录已过期，请重新登录';
  }
  if (lower.includes('403') || lower.includes('forbidden')) {
    return '没有权限执行此操作';
  }
  if (lower.includes('404') || lower.includes('not found')) {
    return '请求的资源不存在';
  }
  if (lower.includes('500') || lower.includes('internal server error')) {
    return '服务器内部错误，请稍后重试';
  }
  if (lower.includes('502') || lower.includes('bad gateway')) {
    return '服务器暂时不可用，请稍后重试';
  }
  if (lower.includes('503') || lower.includes('service unavailable')) {
    return '服务暂时不可用，请稍后重试';
  }
  if (lower.includes('abort') || lower.includes('cancelled')) {
    return '请求已取消';
  }
  return msg.replace(/^error:\s*/i, '') || '发生未知错误';
}

/** 判断错误是否可重试（网络错误、超时、5xx 等） */
export function isRetryable(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : String(err ?? '');
  const lower = msg.toLowerCase();
  return (
    lower.includes('failed to fetch') ||
    lower.includes('networkerror') ||
    lower.includes('timeout') ||
    lower.includes('408') ||
    lower.includes('502') ||
    lower.includes('503') ||
    lower.includes('504') ||
    lower.includes('500')
  );
}

/** 统一 JSON GET/POST/DELETE：自动解包 {ok, request_id, data} 包裹，失败时抛错。
 *  兼容旧格式：无 ok 字段时直接返回整个响应体。
 *  可选外部 AbortSignal 与内部 30s 超时组合（任一触发即中止）。 */
const DEFAULT_TIMEOUT = 30000;

/** 多环境部署：VITE_API_BASE 非空时作为所有请求前缀（如 http://host:8765） */
const API_BASE =
  (import.meta.env.VITE_API_BASE as string | undefined)?.replace(/\/+$/, "") || "";

function withBase(url: string): string {
  return API_BASE && url.startsWith("/") ? API_BASE + url : url;
}

/** 组合外部 signal 与内部超时：任一 abort 都触发 fetch 中止 */
function composeSignal(ms: number, external?: AbortSignal): { signal: AbortSignal; cleanup: () => void } {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(new Error("请求超时，请稍后重试")), ms);
  const onExternalAbort = () => ctrl.abort(external?.reason);
  if (external) {
    if (external.aborted) onExternalAbort();
    else external.addEventListener("abort", onExternalAbort, { once: true });
  }
  return {
    signal: ctrl.signal,
    cleanup: () => {
      clearTimeout(timer);
      if (external) external.removeEventListener("abort", onExternalAbort);
    },
  };
}

/** 统一解包 {ok, request_id, data}：运行时轻量守卫，替代裸 `as T` 断言。
 *  - 响应非对象 → 抛错
 *  - 无 ok 字段（旧格式）→ 原样返回
 *  - ok=false → 抛友好错误
 *  - ok=true 但 data 缺失 → 抛错 */
export function unwrap<T>(json: unknown): T {
  if (json === null || typeof json !== "object") {
    throw new Error("服务器响应格式错误（非对象）");
  }
  const d = json as { ok?: unknown; error?: unknown; message?: unknown; data?: unknown };
  if (typeof d.ok !== "boolean") {
    // 旧格式兼容：无 ok 字段直接返回整个响应体
    return json as unknown as T;
  }
  if (!d.ok) {
    const msg =
      typeof d.error === "string" ? d.error
      : typeof d.message === "string" ? d.message
      : "Unknown error";
    throw new Error(friendlyError(msg));
  }
  if (d.data === undefined || d.data === null) {
    throw new Error("服务器响应格式错误：缺少 data 字段");
  }
  return d.data as T;
}

/** 列表响应守卫：unwrap 后强制 Array.isArray，避免后端返回对象时下游 .map 崩溃 */
export function unwrapList<T>(json: unknown): T[] {
  const v = unwrap<unknown>(json);
  if (!Array.isArray(v)) {
    throw new Error("服务器响应格式错误：预期数组");
  }
  return v as T[];
}

export async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const { signal: s, cleanup } = composeSignal(DEFAULT_TIMEOUT, signal);
  let r: Response;
  try {
    r = await fetch(withBase(url), { signal: s });
  } catch (e) {
    cleanup();
    throw new Error(friendlyError(e));
  }
  cleanup();
  let json: unknown;
  try {
    json = await r.json();
  } catch {
    throw new Error(`服务器返回了无法解析的响应（HTTP ${r.status}）`);
  }
  return unwrap<T>(json);
}

/** 统一 JSON POST：自动解包 {ok, request_id, data}，失败时抛错。兼容旧格式。 */
export async function postJson<T>(url: string, body: unknown, signal?: AbortSignal): Promise<T> {
  const { signal: s, cleanup } = composeSignal(DEFAULT_TIMEOUT, signal);
  let r: Response;
  try {
    r = await fetch(withBase(url), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: s,
    });
  } catch (e) {
    cleanup();
    throw new Error(friendlyError(e));
  }
  cleanup();
  let json: unknown;
  try {
    json = await r.json();
  } catch {
    throw new Error(`服务器返回了无法解析的响应（HTTP ${r.status}）`);
  }
  return unwrap<T>(json);
}

/** 统一 JSON DELETE：自动解包 {ok, request_id, data}，失败时抛错。兼容旧格式。 */
export async function delJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const { signal: s, cleanup } = composeSignal(DEFAULT_TIMEOUT, signal);
  let r: Response;
  try {
    r = await fetch(withBase(url), { method: "DELETE", signal: s });
  } catch (e) {
    cleanup();
    throw new Error(friendlyError(e));
  }
  cleanup();
  let json: unknown;
  try {
    json = await r.json();
  } catch {
    throw new Error(`服务器返回了无法解析的响应（HTTP ${r.status}）`);
  }
  return unwrap<T>(json);
}

/** GET 的容错版：网络/解析失败时返回兜底值（面板首屏不因后端抖动白屏） */
async function safeGet<T>(url: string, fallback: T): Promise<T> {
  try {
    return await getJson<T>(url);
  } catch (e) {
    // 静默返回兜底值，但留痕便于排查"空面板"问题（区分无数据 vs 加载失败）
    console.warn(`[safeGet] GET ${url} 失败，返回兜底值:`, e);
    return fallback;
  }
}

/** 带 TTL 的内存缓存：不变数据（模型配置/技能/工具列表）避免重复请求。
 *  每 5 分钟自动清理过期条目，上限 200 条（LRU：超限时删最旧的 20%）。 */
const _memoCache = new Map<string, { data: unknown; expires: number }>();
const MEMO_MAX = 200;
// 定期清理过期条目（避免长跑后 Map 无限增长）
if (typeof window !== "undefined") {
  setInterval(() => {
    const now = Date.now();
    for (const [key, val] of _memoCache) {
      if (val.expires <= now) _memoCache.delete(key);
    }
  }, 5 * 60 * 1000);
}
async function memoGet<T>(url: string, fallback: T, ttlMs = 60000): Promise<T> {
  const hit = _memoCache.get(url);
  if (hit && hit.expires > Date.now()) {
    // LRU：命中时移到末尾（最新），超限时删最旧的
    _memoCache.delete(url);
    _memoCache.set(url, hit);
    return hit.data as T;
  }
  const data = await safeGet<T>(url, fallback);
  _memoCache.set(url, { data, expires: Date.now() + ttlMs });
  // 超限：删最旧的 20%（Map 按插入序，前 20% 即最旧）
  if (_memoCache.size > MEMO_MAX) {
    const drop = Math.ceil(MEMO_MAX * 0.2);
    let i = 0;
    for (const key of _memoCache.keys()) {
      if (i++ >= drop) break;
      _memoCache.delete(key);
    }
  }
  return data;
}
/** 失效缓存：修改操作后调用，确保下次读取拿到最新数据 */
function invalidateCache(urlPrefix: string): void {
  for (const key of Array.from(_memoCache.keys())) {
    if (key.startsWith(urlPrefix)) _memoCache.delete(key);
  }
}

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

/* ---------------- 子 Agent ---------------- */

export const fetchWorkers = () =>
  safeGet<WorkersResponse>("/api/workers", { workers: [], running: [], available_tools: [] });

export const saveWorker = (w: WorkerDef) => postJson<{ ok?: boolean }>("/api/workers", w);

export const deleteWorker = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/workers?id=${encodeURIComponent(id)}`);

/* ---------------- 技能库 ---------------- */

export const fetchSkills = () =>
  memoGet<{ skills: SkillMeta[]; count: number }>("/api/skills", { skills: [], count: 0 });

export const fetchSkill = (name: string) =>
  getJson<SkillDetail>(`/api/skills/${encodeURIComponent(name)}`);

export const createSkill = (name: string, body: string) =>
  postJson<{ skill?: SkillMeta }>("/api/skills", { name, body }).then((r) => { invalidateCache("/api/skills"); return r; });

export const updateSkill = (name: string, body: string) =>
  postJson<{ skill?: SkillMeta }>(`/api/skills/${encodeURIComponent(name)}`, { body }).then((r) => { invalidateCache("/api/skills"); return r; });

export const deleteSkill = (name: string) =>
  delJson<{ ok?: boolean }>(`/api/skills/${encodeURIComponent(name)}`).then((r) => { invalidateCache("/api/skills"); return r; });

export const importSkill = (url: string, name?: string) =>
  postJson<{ imported: string[] }>("/api/skills/import", { url, name: name || undefined }).then((r) => { invalidateCache("/api/skills"); return r; });

/* ---------------- Agent Plugins 1.0 ---------------- */

export interface PluginInfo {
  name: string;
  version: string;
  description?: string;
  license?: string;
  source?: string;
  skills?: string[];
  mcp_servers?: string[];
  skipped?: string[];
}

export const fetchPlugins = () => safeGet<{ plugins: PluginInfo[] }>("/api/plugins", { plugins: [] });

export const importPlugin = (url: string) =>
  postJson<{ ok: boolean; plugin: PluginInfo; hint?: string }>("/api/plugins", { url });

export const deletePlugin = (name: string) =>
  delJson<{ ok?: boolean }>(`/api/plugins?name=${encodeURIComponent(name)}`);

/* ---------------- 长程任务 ---------------- */

export const fetchTasks = () => safeGet<{ tasks: LongTask[] }>("/api/tasks", { tasks: [] });

export const deleteTask = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/tasks?id=${encodeURIComponent(id)}`);

/* ---------------- 记忆 ---------------- */

export const fetchMemories = () =>
  safeGet<{ memories: MemoryItem[] }>("/api/memories", { memories: [] });

export const memFeedback = (id: number, delta: number) =>
  postJson<{ score: number | null }>("/api/memories", { action: "feedback", id, delta });

export const clearMemories = () => postJson<{ ok?: boolean }>("/api/memories", { action: "clear" });

export const deleteMemory = (id: number) => delJson<{ ok?: boolean }>(`/api/memories?id=${id}`);

/* ---------------- 生图后端 ---------------- */

export const fetchImageConfig = () =>
  safeGet<ImageConfig>("/api/image-config", { backends: {}, default: null });

export const saveImageBackend = (backend: ImageBackend) =>
  postJson<ImageConfig>("/api/image-config", { backend });

export const setImageDefault = (id: string) =>
  postJson<ImageConfig>("/api/image-config", { default: id });

export const deleteImageBackend = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/image-config?id=${encodeURIComponent(id)}`);

/* ---------- 定时任务（automation） ---------- */

export const fetchAutomations = () =>
  safeGet<AutomationList>("/api/automations", { automations: [] });

export const createAutomation = (name: string, prompt: string, schedule: string) =>
  postJson<AutomationList>("/api/automations", { name, prompt, schedule });

export const toggleAutomation = (name: string, enabled: boolean) =>
  postJson<AutomationList>("/api/automations", { name, enabled });

/** 立即执行：把 next_run 拨到现在，调度器下一轮扫描（≤20s）触发 */
export const runAutomationNow = (name: string) =>
  postJson<AutomationList>("/api/automations", { name, run: true });

export const deleteAutomation = (name: string) =>
  delJson<AutomationList>(`/api/automations?name=${encodeURIComponent(name)}`);

/* ---------------- A2A 伙伴 ---------------- */

export const fetchA2a = () =>
  safeGet<A2aResponse>("/api/a2a", { agents: [], count: 0, self_id: "" });

export const addA2aPartner = (card_url: string) =>
  postJson<{ agent?: { name?: string } }>("/api/a2a", { card_url });

export const deleteA2aPartner = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/a2a?id=${encodeURIComponent(id)}`);

/* ---------------- A2A 收件箱 ---------------- */

export const fetchA2aInbox = () =>
  safeGet<A2aInboxResponse>("/api/a2a/inbox", { items: [], unread: 0, count: 0 });

export const markA2aInboxRead = (id: string) =>
  postJson<{ ok?: boolean }>(`/api/a2a/inbox/${encodeURIComponent(id)}/read`, {});

export const deleteA2aInbox = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/a2a/inbox/${encodeURIComponent(id)}`);


/* ---------------- 目录浏览 / 工作目录 ---------------- */

export const browseDir = (path: string) =>
  getJson<BrowseResponse>(`/api/browse?path=${encodeURIComponent(path)}`);

export const mkdirPath = (path: string) =>
  postJson<BrowseResponse>("/api/browse", { action: "mkdir", path });

/* ---------------- 执行轨迹 ---------------- */

export function fetchTrace(): Promise<{ events: TraceEvent[] }> {
  return safeGet<{ events: TraceEvent[] }>("/api/trace", { events: [] });
}


/* ---------------- 产物登记册 ---------------- */

export function fetchArtifacts(params?: {
  type?: string | null;
  thread_id?: string | null;
  q?: string | null;
}): Promise<ArtifactsResponse> {
  const sp = new URLSearchParams();
  if (params?.type) sp.set("type", params.type);
  if (params?.thread_id) sp.set("thread_id", params.thread_id);
  if (params?.q) sp.set("q", params.q);
  const qs = sp.toString();
  return safeGet<ArtifactsResponse>("/api/artifacts" + (qs ? "?" + qs : ""), {
    items: [], categories: [], threads: [],
  });
}

export async function deleteArtifact(id: string): Promise<boolean> {
  try {
    const d = await delJson<{ ok?: boolean }>("/api/artifacts/" + id);
    return !!d.ok;
  } catch {
    return false;
  }
}

/* ---------------- 上传 ---------------- */

export async function uploadFile(file: File, threadId: string, signal?: AbortSignal): Promise<UploadedFile[]> {
  const fd = new FormData();
  fd.append("file", file);
  fd.append("thread_id", threadId);
  const r = await fetch("/api/upload", { method: "POST", body: fd, signal });
  const d = (await r.json()) as { ok?: boolean; data?: { ok?: boolean; files?: UploadedFile[] }; error?: string };
  if (!r.ok || !d.ok) throw new Error(d.error || "上传失败");
  return d.data?.files || [];
}

/* ---------------- 对话 ---------------- */

export const stopGeneration = (thread_id: string | null) =>
  postJson<{ ok?: boolean }>("/api/stop", { thread_id });

export const clearThreadOnServer = (thread_id: string) =>
  postJson<{ thread_id: string; cleared: boolean }>("/api/clear", { thread_id });

/** 送进 /api/chat 的历史消息：剔除审批占位，只留 role + content */
export function toWireMessages(msgs: ChatMessage[]): { role: string; content: MsgContent }[] {
  return msgs
    .filter((m) => !m.pending)
    .map((m) => ({ role: m.role, content: m.content ?? "" }));
}

/* ---------------- MCP 连接器中心（插件化 P0） ---------------- */
export const fetchMcpServers = () => getJson<{ servers: McpServerInfo[] }>("/api/mcp");

export const addMcpServer = (s: {
  name: string;
  transport: "stdio" | "http";
  command?: string;
  args?: string[];
  url?: string;
  env?: Record<string, string>;
  include_tools?: string[];
  description?: string;
}) => postJson<{ ok?: boolean; name?: string; attached?: string[]; warn?: string }>("/api/mcp", s);

export const toggleMcpServer = (name: string, enabled: boolean) =>
  postJson<{ ok?: boolean; name?: string; attached?: string[] }>("/api/mcp/toggle", { name, enabled });

export const deleteMcpServer = (name: string) =>
  delJson<{ ok?: boolean }>("/api/mcp?name=" + encodeURIComponent(name));

/* ---------------- 市场（P1） ---------------- */
export const fetchMarket = (q = "", limit = 24) =>
  getJson<{ items: MarketItem[]; count: number }>(
    "/api/market?q=" + encodeURIComponent(q) + "&limit=" + limit);

export const installMarket = (p: {
  id: string;
  env?: Record<string, string>;
  placeholders?: Record<string, string>;
  include_tools?: string[];
}) => postJson<{ ok?: boolean; attached?: string[]; warn?: string; hint?: string }>(
  "/api/market/install", p);

export const uninstallMarket = (name: string) =>
  delJson<{ ok?: boolean }>("/api/market?name=" + encodeURIComponent(name));

/* ---------- Agent 即编译器：程序注册表 / 路由 / 摊销 ---------- */

export const fetchPrograms = () =>
  safeGet<{
    routing_enabled: boolean;
    routing_env: string;
    programs: ProgramSummary[];
    count: number;
    route_preview?: string | null;
  }>("/api/program", { routing_enabled: false, routing_env: "0", programs: [], count: 0 });

export const programPost = (body: Record<string, unknown>) =>
  postJson<Record<string, unknown>>("/api/program", body);

export interface TaskArtifact {
  path: string;
  name: string;
  size: number;
  sha256: string;
}

export interface TaskApp {
  name: string;
  html: string;
  size: number;
  sha256: string;
}

export interface TaskExecution {
  thread_id: string;
  can_save: boolean;
  reason: string;
  workdir: string;
  artifacts: TaskArtifact[];
  apps?: TaskApp[];
  query_result?: { content: string; sha256: string; structure: Record<string, unknown> } | null;
  detected_tests?: string[];
  auto_program?: { id: string; version: number; routed: boolean; accepted: boolean; note: string } | null;
  tools: { name: string; ok: boolean; error?: string; result: string }[];
  program: { id: string; version: number; status: string; reason?: string; reused: boolean; fallback?: boolean; acceptance?: { scope?: string } } | null;
  recovery: { status: string; summary: string; has_pending_effects: boolean } | null;
}

export const fetchTaskExecution = (threadId: string) =>
  getJson<{ session: TaskExecution; programs: ProgramSummary[] }>(
    `/api/program?thread_id=${encodeURIComponent(threadId)}`);

export const inspectTaskArtifact = (threadId: string, path: string) =>
  postJson<{ path: string; sha256: string; size: number; content: string; binary: boolean; truncated: boolean }>(
    "/api/program", { action: "inspect_artifact", thread_id: threadId, path });

export const saveTaskProgram = (threadId: string, expected: Record<string, string>, querySha256?: string,
                                appSha256s: string[] = []) =>
  postJson<{ id: string; version: number; note: string }>("/api/program", {
    action: "save_session", thread_id: threadId,
    artifact_paths: Object.keys(expected), expected_sha256: expected, query_sha256: querySha256,
    app_sha256s: appSha256s,
  });

/** 画布试运行：传入当前 artifact + 输入，返回逐节点产出/顺序/最终输出 */
export interface WorkflowDebugResult {
  order: string[];
  outputs: Record<string, Record<string, unknown>>;
  branch_choice?: string | null;
  final?: string | null;
  error?: string | null;
}
export const debugRunWorkflow = (artifact: Record<string, unknown>, message: string) =>
  postJson<WorkflowDebugResult>("/api/program",
    { action: "debug_run", artifact, message });


/* ---------------- RAG 知识库 ---------------- */

/** 获取知识库文档列表 */
export const fetchRagDocuments = () =>
  safeGet<RagDocumentsResponse>("/api/rag/documents", { documents: [], total: 0, total_chunks: 0, backend: "unknown" });

/** 搜索知识库 */
export const searchRag = (query: string, top_k = 5) =>
  getJson<RagSearchResponse>(
    "/api/rag/search?q=" + encodeURIComponent(query) + "&top_k=" + top_k);

/** 添加文档到知识库 */
export const addRagDocument = (content: string, metadata?: Record<string, unknown>) =>
  postJson<RagAddResponse>("/api/rag/documents", { content, metadata: metadata || {} });

/** 上传文件到知识库（multipart/form-data） */
export const uploadRagDocument = async (file: File): Promise<RagUploadResponse> => {
  const formData = new FormData();
  formData.append("file", file);
  try {
    const r = await fetch("/api/rag/upload", {
      method: "POST",
      body: formData,
      signal: AbortSignal.timeout(60000),
    });
    if (!r.ok) throw new Error(`上传失败（${r.status}）`);
    const d = await r.json();
    if (typeof d.ok === "boolean" && !d.ok) throw new Error(d.error || "上传失败");
    if (typeof d.ok === "boolean" && d.data) return d.data as RagUploadResponse;
    return d as RagUploadResponse;
  } catch (e) {
    if (e instanceof DOMException && e.name === "TimeoutError") throw new Error("上传超时，请检查网络后重试");
    throw e;
  }
};

/** 删除文档及其向量分块 */
export const deleteRagDocument = (docId: string) =>
  delJson<RagDeleteResponse>(`/api/rag/documents/${encodeURIComponent(docId)}`);

/** 重新向量化文档 */
export const reindexRagDocument = (docId: string) =>
  postJson<RagReindexResponse>(`/api/rag/documents/${encodeURIComponent(docId)}/reindex`, {});

/** 获取文档详情（含分块列表） */
export const fetchRagDocumentDetail = (docId: string) =>
  safeGet<any>(`/api/rag/documents/${encodeURIComponent(docId)}`, { document: null, chunks: [] });
/* ---------------- 多智能体编排 ---------------- */

/** 获取可用的预定义角色列表 */
export const fetchOrchestrationAgents = () =>
  safeGet<OrchestrationAgentsResponse>("/api/orchestration/agents", { agents: [], count: 0 });

/** 获取可用的编排模式列表 */
export const fetchOrchestrationModes = () =>
  safeGet<OrchestrationModesResponse>("/api/orchestration/modes", { modes: [] });

/** 运行多智能体编排任务 */
export const runOrchestration = (task: string, mode: string, roles: string[]) =>
  postJson<OrchestrationRunResponse>("/api/orchestration/run", { task, mode, roles });

/* ---------------- 插件管理（新系统） ---------------- */

/** 获取新插件系统的所有插件列表 */
export const fetchManagerPlugins = () =>
  safeGet<ManagerPluginsResponse>("/api/plugins/manager", { plugins: [], count: 0 });

/**
 * 启用插件（后端返回 {ok, name} 直接在顶层，不走 _success 包裹）
 * postJson 已兼容无 ok 字段的旧格式，统一走错误处理
 */
export const enableManagerPlugin = (name: string) =>
  postJson<ManagerPluginActionResponse>("/api/plugins/manager/enable", { name });

/** 禁用插件 */
export const disableManagerPlugin = (name: string) =>
  postJson<ManagerPluginActionResponse>("/api/plugins/manager/disable", { name });

/** 卸载插件 */
export const uninstallManagerPlugin = (name: string) =>
  postJson<ManagerPluginActionResponse>("/api/plugins/manager/uninstall", { name });
/* ---------------- 评估框架 ---------------- */

/** 获取评估数据集列表 */
export const fetchEvalDatasets = () =>
  safeGet<EvalDatasetsResponse>("/api/eval/datasets", { datasets: [], count: 0 });

/** 获取评估报告列表 */
export const fetchEvalReports = () =>
  safeGet<EvalReportsResponse>("/api/eval/reports", { reports: [], count: 0 });

/** 运行评估（支持参数配置：数据集/评分器/Agent类型/样本数/并发数） */
export const runEval = (params?: EvalRunRequest) =>
  postJson<EvalRunResponse>("/api/eval/run", params || {});

/* ---------------- API 密钥管理 ---------------- */

/** 获取 API 密钥列表 */
export const fetchApiKeys = () =>
  safeGet<ApiKeysResponse>("/api/security/api-keys", { keys: [], count: 0 });

/** 创建新 API 密钥（明文仅此次返回） */
export const createApiKey = (params: ApiKeyCreateRequest) =>
  postJson<ApiKeyCreateResponse>("/api/security/api-keys", params);

/** 删除 API 密钥 */
export const deleteApiKey = (keyId: string) =>
  delJson<ApiKeyDeleteResponse>(`/api/security/api-keys/${encodeURIComponent(keyId)}`);

/** 轮换 API 密钥（撤销旧的，生成新的） */
export const rotateApiKey = (keyId: string) =>
  postJson<ApiKeyRotateResponse>(`/api/security/api-keys/${encodeURIComponent(keyId)}/rotate`, {});

/* ---------------- 会话异常恢复（任务5） ---------------- */

export interface InterruptedSession {
  thread_id: string;
  status: string;
  summary: string;
  message_count: number;
  last_tool_call_id: string | null;
  has_pending_effects: boolean;
  updated_at: number;
}

export const fetchInterruptedSessions = () =>
  getJson<{ sessions: InterruptedSession[]; total: number }>("/api/sessions/interrupted");

export const recoverSession = (threadId: string) =>
  postJson<{ thread_id: string; status: string; needs_confirmation: boolean }>(
    `/api/sessions/${encodeURIComponent(threadId)}/recover`, {});

export const discardSession = (threadId: string) =>
  postJson<{ thread_id: string; discarded: boolean }>(
    `/api/sessions/${encodeURIComponent(threadId)}/discard`, {});

/* ---------------- 会话回放 ---------------- */

/** 获取会话回放列表（支持分页和搜索） */
export const fetchReplays = (page = 1, pageSize = 50, q = "") => {
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (q) params.set("q", q);
  return getJson<ReplayListResponse>(`/api/replays?${params.toString()}`);
};

/** 获取单个会话回放详情 */
export const fetchReplayDetail = (threadId: string) =>
  getJson<ReplaySession>(`/api/replays/${encodeURIComponent(threadId)}`);


/* ---------------- AI 建议后续问题 ---------------- */
/** 根据当前会话上下文生成 2-3 个推荐的后续问题（独立请求，不污染当前会话） */
export async function generateFollowups(threadId: string, lastMessage: string): Promise<string[]> {
  if (!lastMessage.trim()) return [];
  try {
    const r = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        thread_id: threadId + "_followup",
        message: "基于以上对话，生成 3 个用户可能想问的后续问题，每个问题一行，不要编号，不要解释，直接输出问题：\n\n" + lastMessage.slice(-500),
        stream: false,
      }),
    });
    if (!r.ok) return [];
    const d = await r.json();
    const text = d?.reply || d?.data?.reply || d?.message || "";
    if (!text) return [];
    return text
      .split("\n")
      .map((s: string) => s.replace(/^[\d.\-\*]+\s*/, "").trim())
      .filter((s: string) => s.length > 4 && s.length < 80)
      .slice(0, 3);
  } catch {
    return [];
  }
}


/* ---------------- 本地大模型推理 ---------------- */
export interface LocalLlmStatus {
  running: boolean;
  port: number | null;
  model: string | null;
  binary_exists: boolean;
  models_dir: string;
  preset_models: Array<{ id: string; name: string; size: string; desc: string; url: string; filename: string }>;
  local_models: Array<{ filename: string; path: string; size_mb: number; size: string }>;
  downloads: Record<string, { total: number; downloaded: number; status: string; filename: string; error?: string }>;
  auto_start_enabled?: boolean;
  idle_timeout_minutes?: number;
  last_request_ago_sec?: number | null;
}

export const fetchLocalLlmStatus = () => safeGet<LocalLlmStatus>("/api/local-llm/status", {
  running: false, port: null, model: null, binary_exists: false,
  models_dir: "", preset_models: [], local_models: [], downloads: {},
  auto_start_enabled: false, idle_timeout_minutes: 30, last_request_ago_sec: null,
});

export const downloadLocalModel = (model_id: string) =>
  postJson<{ ok: boolean; message?: string; error?: string }>("/api/local-llm/download", { model_id });

export const startLocalLlm = (model: string, port = 18080, n_gpu_layers = -1, n_ctx = 4096) =>
  postJson<{ ok: boolean; message?: string; error?: string; port?: number }>("/api/local-llm/start", { model, port, n_gpu_layers, n_ctx });

export const stopLocalLlm = () => postJson<{ ok: boolean; message?: string }>("/api/local-llm/stop", {});

export const setLocalLlmAutoStart = (enabled: boolean, idle_timeout_minutes = 30) =>
  postJson<{ ok: boolean; message?: string; auto_start_enabled?: boolean; idle_timeout_minutes?: number }>("/api/local-llm/auto-start", { enabled, idle_timeout_minutes });

export const ensureLocalLlmStarted = () =>
  getJson<{ ok: boolean; message?: string; already_running?: boolean; auto_start?: boolean; no_model?: boolean }>("/api/local-llm/ensure-started");

export const addLocalModel = (model: { id: string; name: string; url: string; filename: string; size?: string; desc?: string }) =>
  postJson<{ ok: boolean; message?: string; error?: string }>("/api/local-llm/models/add", model);

export const removeLocalModel = (model_id: string) =>
  delJson<{ ok: boolean; message?: string; error?: string }>(`/api/local-llm/models/${encodeURIComponent(model_id)}`);

/* ================= 文件级快照 ================= */
export interface FileSnapshot {
  id: string;
  ts: string;
  thread_id: string;
  operation: string;
  target: string;
  kind: "file" | "dir" | "missing";
  restored: boolean;
}

export const fetchSnapshots = (thread_id = "") =>
  getJson<FileSnapshot[]>(`/api/snapshots${thread_id ? `?thread_id=${encodeURIComponent(thread_id)}` : ""}`)
    .then((v) => (Array.isArray(v) ? v : []));

export const restoreSnapshot = (snapshot_id: string) =>
  postJson<{ ok: boolean; id: string; target: string; kind: string }>("/api/snapshots/restore", { snapshot_id });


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

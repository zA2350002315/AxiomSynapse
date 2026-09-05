/* ================= REST 客户端：与 app/server.py 的端点一一对应 =================
   全部走相对路径 —— 开发期由 vite proxy 转发到 127.0.0.1:8765，
   生产期构建产物由同一个 python 服务托管，同源直连。                            */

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
  RuleMeta,
  RuntimeSettings,
  SkillDetail,
  SkillMeta,
  ToolsResponse,
  TraceEvent,
  UploadedFile,
  WorkerDef,
  WorkersResponse,
  ArtifactsResponse,
  ProgramSummary,
} from "../types";

/** 统一 JSON GET：失败时抛错，调用方决定降级策略 */
async function getJson<T>(url: string): Promise<T> {
  const r = await fetch(url);
  const d = (await r.json()) as T & { error?: string };
  if (!r.ok && d?.error) throw new Error(d.error);
  return d;
}

/** 统一 JSON POST，自动检查 body.error */
async function postJson<T>(url: string, body: unknown): Promise<T> {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const d = (await r.json()) as T & { error?: string };
  if (d?.error) throw new Error(d.error);
  return d;
}

async function delJson<T>(url: string): Promise<T> {
  const r = await fetch(url, { method: "DELETE" });
  const d = (await r.json()) as T & { error?: string };
  if (d?.error) throw new Error(d.error);
  return d;
}

/** GET 的容错版：网络/解析失败时返回兜底值（面板首屏不因后端抖动白屏） */
async function safeGet<T>(url: string, fallback: T): Promise<T> {
  try {
    return await getJson<T>(url);
  } catch {
    return fallback;
  }
}

/* ---------------- 工具组 ---------------- */

export const fetchTools = () =>
  safeGet<ToolsResponse>("/api/tools", { tools: [], active_groups: "all" });

/** groups=null 表示放开全部工具组；数组则是白名单 */
export const pushGroups = (groups: string[] | null) =>
  postJson<{ active_groups: "all" | string[] }>("/api/groups", { groups });

/* ---------------- 模型 ---------------- */

export const fetchModels = () => safeGet<{ models: string[] }>("/api/models", { models: [] });

export const fetchModelsConfig = () =>
  safeGet<ModelsConfig>("/api/models-config", { providers: {}, models: [] });

/** 建立/更新一个「连接」（provider + 其 chat 模型，即时重注册进路由器） */
export const saveConnection = (connection: ConnectionDef) =>
  postJson<ModelsConfig>("/api/models-config", { connection });

/** 设置默认模型 */
export const saveDefaultModel = (default_model: string) =>
  postJson<ModelsConfig>("/api/models-config", { default_model });

/** WorkBuddy 式快速添加单模型（URL + Key + 模型名，provider 按 host 自动生成） */
export const saveQuickModel = (model: {
  id: string;
  base_url: string;
  api_key?: string;
  model: string;
  label?: string;
}) => postJson<ModelsConfig>("/api/models-config", { model });

/** 删除一个「连接」（仅删 chat 模型，保留生图后端） */
export const deleteConnection = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/models-config?kind=connection&id=${encodeURIComponent(id)}`);

/** 删除单个模型条目（平铺列表用） */
export const deleteModel = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/models-config?kind=model&id=${encodeURIComponent(id)}`);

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

export const fetchSettings = () => safeGet<RuntimeSettings>("/api/settings", {});

export const saveSettings = (patch: Partial<RuntimeSettings>) =>
  postJson<RuntimeSettings>("/api/settings", patch);

/* ---------------- 子 Agent ---------------- */

export const fetchWorkers = () =>
  safeGet<WorkersResponse>("/api/workers", { workers: [], running: [], available_tools: [] });

export const saveWorker = (w: WorkerDef) => postJson<{ ok?: boolean }>("/api/workers", w);

export const deleteWorker = (id: string) =>
  delJson<{ ok?: boolean }>(`/api/workers?id=${encodeURIComponent(id)}`);

/* ---------------- 技能库 ---------------- */

export const fetchSkills = () =>
  safeGet<{ skills: SkillMeta[]; count: number }>("/api/skills", { skills: [], count: 0 });

export const fetchSkill = (name: string) =>
  getJson<SkillDetail>(`/api/skills/${encodeURIComponent(name)}`);

export const createSkill = (name: string, body: string) =>
  postJson<{ skill?: SkillMeta }>("/api/skills", { name, body });

export const updateSkill = (name: string, body: string) =>
  postJson<{ skill?: SkillMeta }>(`/api/skills/${encodeURIComponent(name)}`, { body });

export const deleteSkill = (name: string) =>
  delJson<{ ok?: boolean }>(`/api/skills/${encodeURIComponent(name)}`);

export const importSkill = (url: string, name?: string) =>
  postJson<{ imported: string[] }>("/api/skills/import", { url, name: name || undefined });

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

/* ---------------- 自我改进规则 ---------------- */

export const fetchRules = () => safeGet<{ rules: RuleMeta[]; count: number }>(
  "/api/rules", { rules: [], count: 0 });

export const deleteRule = (errorType: string) =>
  delJson<{ ok?: boolean; rules: RuleMeta[] }>(
    `/api/rules?error_type=${encodeURIComponent(errorType)}`);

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

/* ---------------- 运行日志 ---------------- */

export interface LogEntry {
  ts: number;
  text: string;
  /** info / warn / ok / error（后端按内容推断） */
  level?: string;
  /** 全局递增序号（SSE 重连快照去重用） */
  seq?: number;
}

export interface LogsResponse {
  entries: LogEntry[];
  total: number;
  offset: number;
  limit: number;
}

/** 增量拉取后端内存日志环：传 offset=已见条数 只返回新行；省略 offset 返回最近 limit 条 */
export const fetchLogs = (offset?: number, limit = 300) =>
  getJson<LogsResponse>(
    offset === undefined
      ? `/api/logs?limit=${limit}`
      : `/api/logs?offset=${offset}&limit=${limit}`,
  );

/* ---------------- 目录浏览 / 工作目录 ---------------- */

export const browseDir = (path: string) =>
  getJson<BrowseResponse>(`/api/browse?path=${encodeURIComponent(path)}`);

export const mkdirPath = (path: string) =>
  postJson<BrowseResponse>("/api/browse", { action: "mkdir", path });

/* ---------------- 执行轨迹 ---------------- */

export async function fetchTrace(): Promise<{ events: TraceEvent[] }> {
  try {
    const r = await fetch("/api/trace");
    if (!r.ok) return { events: [] };
    return (await r.json()) as { events: TraceEvent[] };
  } catch {
    return { events: [] };
  }
}


/* ---------------- 产物登记册 ---------------- */

export async function fetchArtifacts(params?: {
  type?: string | null;
  thread_id?: string | null;
  q?: string | null;
}): Promise<ArtifactsResponse> {
  const sp = new URLSearchParams();
  if (params?.type) sp.set("type", params.type);
  if (params?.thread_id) sp.set("thread_id", params.thread_id);
  if (params?.q) sp.set("q", params.q);
  const qs = sp.toString();
  try {
    const r = await fetch("/api/artifacts" + (qs ? "?" + qs : ""));
    if (!r.ok) return { items: [], categories: [], threads: [] };
    return (await r.json()) as ArtifactsResponse;
  } catch {
    return { items: [], categories: [], threads: [] };
  }
}

export async function deleteArtifact(id: string): Promise<boolean> {
  try {
    const r = await fetch("/api/artifacts/" + id, { method: "DELETE" });
    if (!r.ok) return false;
    const d = (await r.json()) as { ok?: boolean };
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
  const d = (await r.json()) as { ok?: boolean; files?: UploadedFile[]; error?: string };
  if (!r.ok || !d.ok) throw new Error(d.error || "上传失败");
  return d.files || [];
}

/* ---------------- 对话 ---------------- */

export const stopGeneration = (thread_id: string | null) =>
  postJson<{ ok?: boolean }>("/api/stop", { thread_id });

/** 服务端会把 __clear__ 当作清空该 thread 的检查点信号 */
export function clearThreadOnServer(thread_id: string): void {
  void fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ messages: [{ role: "user", content: "__clear__" }], thread_id }),
  }).catch(() => {});
}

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

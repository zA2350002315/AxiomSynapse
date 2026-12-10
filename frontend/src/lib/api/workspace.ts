import type {
  A2aInboxResponse,
  A2aResponse,
  ArtifactsResponse,
  AutomationList,
  BrowseResponse,
  ChatMessage,
  LongTask,
  MarketItem,
  McpServerInfo,
  MemoryItem,
  MsgContent,
  ProgramSummary,
  SkillDetail,
  SkillMeta,
  TraceEvent,
  UploadedFile,
  WorkerDef,
  WorkersResponse,
} from "../../types";
import { delJson, getJson, invalidateCache, memoGet, postJson, safeGet } from "./client";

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



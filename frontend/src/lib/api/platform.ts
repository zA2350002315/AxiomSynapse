import type {
  ApiKeyCreateRequest,
  ApiKeyCreateResponse,
  ApiKeyDeleteResponse,
  ApiKeyRotateResponse,
  ApiKeysResponse,
  EvalDatasetsResponse,
  EvalReportsResponse,
  EvalRunRequest,
  EvalRunResponse,
  ManagerPluginActionResponse,
  ManagerPluginsResponse,
  OrchestrationAgentsResponse,
  OrchestrationModesResponse,
  OrchestrationRunResponse,
  RagAddResponse,
  RagDeleteResponse,
  RagDocumentsResponse,
  RagReindexResponse,
  RagSearchResponse,
  RagUploadResponse,
  ReplayListResponse,
  ReplaySession,
} from "../../types";
import { delJson, getJson, postJson, safeGet } from "./client";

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



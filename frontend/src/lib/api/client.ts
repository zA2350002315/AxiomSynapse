/* ================= HTTP 客户端基础设施（解包 / 超时 / 缓存） ================= */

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
export async function safeGet<T>(url: string, fallback: T): Promise<T> {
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
export async function memoGet<T>(url: string, fallback: T, ttlMs = 60000): Promise<T> {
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
export function invalidateCache(urlPrefix: string): void {
  for (const key of Array.from(_memoCache.keys())) {
    if (key.startsWith(urlPrefix)) _memoCache.delete(key);
  }
}


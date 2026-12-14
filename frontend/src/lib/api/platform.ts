import { getJson, postJson } from "./client";

/* ---------------- 会话异常恢复 ---------------- */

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

/* ---------------- AI 建议后续问题 ---------------- */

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

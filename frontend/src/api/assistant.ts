import { API_BASE, authFetch, authHeaders, handleStreamUnauthorized, iterSSEFrames, readApiError, readUnauthorizedError, requestIdOf } from "./client";
import { SSETerminalError, withSSETimeoutGen } from "./sse";
import type { ChatMessage } from "../types/api";

export type AssistantTurnStatus = "completed" | "partial" | "failed" | "awaiting_action" | "budget_exhausted" | "timed_out";
export interface AssistantToolStatus {
  type: "tool_status";
  tool: string;
  call_id: string;
  status: "running" | "completed" | "failed";
  error?: string;
  duration_ms?: number;
}
export type AssistantEvent =
  | { type: "turn"; turn_id: string }
  | { type: "token"; content: string }
  | AssistantToolStatus
  | { type: "action"; action: string; action_id?: string; path?: string; mode?: string; topic?: string }
  | { type: "done"; terminal: "success" | "error"; status: AssistantTurnStatus };

export interface AssistantActionReceipt {
  status?: string;
  session_id?: string;
  message?: string;
  reused?: boolean;
}

export async function reportAssistantAction(
  actionId: string,
  succeeded: boolean,
  sessionId?: string,
): Promise<AssistantActionReceipt> {
  const res = await authFetch(`${API_BASE}/assistant/actions/${encodeURIComponent(actionId)}/result`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ succeeded, session_id: sessionId }),
  });
  if (!res.ok) throw await readApiError(res, "执行结果回写失败，请在工作台中确认。");
  try {
    const raw = await res.text();
    if (!raw.trim()) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? (parsed as AssistantActionReceipt) : {};
  } catch {
    return {};
  }
}

/**
 * Load assistant chat history for the current user.
 */
export async function fetchAssistantHistory(): Promise<ChatMessage[]> {
  const res = await authFetch(`${API_BASE}/assistant/history`);
  if (!res.ok) throw await readApiError(res);
  const data = await res.json();
  return data.messages || [];
}

/**
 * Clear all assistant chat history for the current user.
 */
export async function clearAssistantHistory(): Promise<void> {
  const res = await authFetch(`${API_BASE}/assistant/history`, {
    method: "DELETE",
  });
  if (!res.ok) throw await readApiError(res);
}

/**
 * Fetch personalized welcome-back message (null if new user).
 */
export async function fetchWelcomeMessage(): Promise<string | null> {
  const res = await authFetch(`${API_BASE}/assistant/welcome`);
  if (!res.ok) return null;
  const data = await res.json();
  return data.message || null;
}

/**
 * Stream assistant chat via SSE.
 * Yields parsed events: { type: "token"|"action"|"done", ... }
 */
export function streamAssistantChat(message: string, signal?: AbortSignal): AsyncGenerator<AssistantEvent> {
  return withSSETimeoutGen(async function* (innerSignal) {
    const res = await fetch(`${API_BASE}/assistant/chat`, {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ message }),
      signal: innerSignal,
    });

    if (handleStreamUnauthorized(res)) {
      throw await readUnauthorizedError(res, "登录已过期，请重新登录");
    }

    if (!res.ok) {
      throw await readApiError(res);
    }

    let sawDone = false;
    let terminal: Extract<AssistantEvent, { type: "done" }> | null = null;
    let errorMessage: string | null = null;
    let streamRequestId = "";
    for await (const event of iterSSEFrames(res)) {
      if (!streamRequestId && typeof event.request_id === "string") streamRequestId = event.request_id;
      if (event.type === "error") {
        errorMessage = event.message || "AI 服务暂时不可用，请稍后重试";
        continue;
      }
      if (event.type === "done") {
        sawDone = true;
        terminal = event;
        if (event.terminal === "error" && !errorMessage) {
          errorMessage = event.status === "budget_exhausted" ? "本轮已达到处理上限，任务尚未全部完成。" : "本轮查询未成功，请稍后重试。";
        }
        // Validate stream completion before yielding a terminator to consumers.
        continue;
      }
      if (["token", "action", "tool_status", "turn"].includes(event.type)) yield event as AssistantEvent;
    }
    // A business terminal is forwarded only after the complete transport was read.
    if (terminal) yield terminal;
    const requestId = streamRequestId || requestIdOf(res);
    if (errorMessage) throw new SSETerminalError(errorMessage, "error", requestId);
    if (!sawDone) {
      throw new SSETerminalError("连接提前关闭，未收到完成事件，请重试", "incomplete", requestId);
    }
  }, undefined, signal);
}

import { API_BASE, authFetch, iterSSEFrames, readApiError, requestIdOf } from "./client";
import { dispatchGenerationEvent, type GenerationCallbacks, type GenerationResult, type QuestionQuality } from "../types/generation";
export type { PipelineStageEvent, RAGRetrievalMetrics } from "../types/generation";
import { fetchSSE, withSSETimeout, SSETerminalError, type SSECallbacks } from "./sse";
import type {
  InterviewStartResponse,
  EndInterviewResponse,
  Profile,
  DueReview,
} from "../types/api";

export const BUILTIN_TOPIC_FALLBACK_NAMES: Record<string, string> = {
  resume_gaps: "简历补充知识",
};

export function extractTopicNameMap(raw: unknown): Record<string, string> {
  const map: Record<string, string> = { ...BUILTIN_TOPIC_FALLBACK_NAMES };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return map;
  for (const [key, val] of Object.entries(raw as Record<string, any>)) {
    if (typeof val === "string" && val.trim()) {
      map[key] = val.trim();
    } else if (val && typeof val === "object" && typeof val.name === "string" && val.name.trim()) {
      map[key] = val.name.trim();
    }
  }
  return map;
}

export function resolveTopicDisplayName(
  topic: string | null | undefined,
  explicitTopicName?: string | null,
  topicNames?: Record<string, string> | null,
): string {
  if (!topic) return "";
  if (explicitTopicName && explicitTopicName.trim() && explicitTopicName !== topic) {
    return explicitTopicName.trim();
  }
  const mapped = topicNames?.[topic] ?? BUILTIN_TOPIC_FALLBACK_NAMES[topic];
  if (mapped && mapped.trim()) return mapped.trim();
  if (explicitTopicName && explicitTopicName.trim()) return explicitTopicName.trim();
  return topic;
}

export async function getTopics(): Promise<any> {
  const res = await authFetch(`${API_BASE}/topics`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function createTopic(
  name: string,
  icon: string = "FileText",
  enabled: boolean = true,
): Promise<any> {
  const res = await authFetch(`${API_BASE}/topics`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, icon, enabled }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function updateTopic(
  key: string,
  patch: { enabled?: boolean; name?: string; icon?: string },
): Promise<{ ok: boolean; key: string; topic: { name: string; icon?: string; dir?: string; enabled: boolean } }> {
  const res = await authFetch(`${API_BASE}/topics/${encodeURIComponent(key)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function batchUpdateTopicsEnabled(
  enabled: boolean,
  keys?: string[],
): Promise<{ ok: boolean; topics: Record<string, { name: string; icon?: string; dir?: string; enabled: boolean }> }> {
  const res = await authFetch(`${API_BASE}/topics/enabled`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled, ...(keys ? { keys } : {}) }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function deleteTopic(key: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/topics/${encodeURIComponent(key)}`, { method: "DELETE" });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Resume ──

export async function getResumeStatus(): Promise<any> {
  const res = await authFetch(`${API_BASE}/resume/status`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function uploadResume(file: File): Promise<any> {
  const form = new FormData();
  form.append("file", file);
  const res = await authFetch(`${API_BASE}/resume/upload`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function startInterview(
  mode: string,
  topic: string | null = null,
  callbacks?: SSECallbacks,
  actionId?: string,
  externalSignal?: AbortSignal,
  requestKey?: string,
): Promise<InterviewStartResponse> {
  return fetchSSE<InterviewStartResponse>(`${API_BASE}/interview/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, topic, request_key: requestKey ?? crypto.randomUUID(), action_id: actionId }),
  }, callbacks, externalSignal);
}

interface StreamCallbacks extends GenerationCallbacks {
  onDone?: (event: GenerationResult) => void;
  onError?: (message: string) => void;
}

export async function startInterviewStream(
  mode: string,
  topic: string | null,
  callbacks: StreamCallbacks,
  externalSignal?: AbortSignal,
  questionCount = 10,
  target?: { weak_point_id: string },
  requestKey?: string,
): Promise<void> {
  const { onDone, onError } = callbacks;
  await withSSETimeout(async (signal) => {
    const res = await authFetch(`${API_BASE}/interview/start-stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, topic, request_key: requestKey ?? crypto.randomUUID(), question_count: questionCount, ...target }),
      signal,
    });
    if (!res.ok) throw await readApiError(res);

    let result: GenerationResult | null = null;
    let quality: QuestionQuality | undefined;
    let sawDone = false;
    let errorMessage: string | null = null;
    let streamRequestId = "";
    for await (const event of iterSSEFrames(res)) {
      if (!streamRequestId && typeof event.request_id === "string" && event.request_id) {
        streamRequestId = event.request_id;
      }
      dispatchGenerationEvent(event, callbacks);
      if (event.type === "quality") quality = event.data;
      else if (event.type === "complete") result = event.data;
      else if (event.type === "done") {
        sawDone = true;
        if (event.terminal === "error" && !errorMessage) errorMessage = "出题失败，请稍后重试";
      }
      else if (event.type === "error") {
        errorMessage = event.message || "出题失败，请稍后重试";
      }
    }

    if (errorMessage) {
      const requestId = streamRequestId || requestIdOf(res);
      const error = new SSETerminalError(errorMessage, "error", requestId);
      // Home already surfaced the callback error; mark it so its catch block
      // does not show the same toast a second time.
      onError?.(error.message);
      (error as Error & { handled?: boolean }).handled = !!onError;
      throw error;
    }
    if (!sawDone || !result?.session_id) {
      throw new SSETerminalError(
        "出题连接提前关闭，未收到完成事件，请重试",
        "incomplete",
        streamRequestId || requestIdOf(res),
      );
    }
    onDone?.({ ...result, quality: result.quality ?? quality });
  }, undefined, externalSignal);
}

export async function previewJobPrep(payload: any, callbacks?: SSECallbacks, signal?: AbortSignal): Promise<any> {
  return fetchSSE(`${API_BASE}/job-prep/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }, callbacks, signal);
}

export async function startJobPrep(payload: any, callbacks?: SSECallbacks, signal?: AbortSignal, requestKey?: string): Promise<any> {
  return fetchSSE(`${API_BASE}/job-prep/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...payload, request_key: requestKey ?? crypto.randomUUID() }),
  }, callbacks, signal);
}

export async function sendMessage(
  sessionId: string,
  message: string,
  callbacks?: SSECallbacks,
  signal?: AbortSignal,
): Promise<any> {
  return fetchSSE(`${API_BASE}/interview/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, message }),
  }, callbacks, signal);
}

export async function regenerateResumeReply(
  sessionId: string,
  message: string,
  callbacks?: SSECallbacks,
  signal?: AbortSignal,
  force = false,
): Promise<any> {
  return fetchSSE(`${API_BASE}/interview/regenerate/${sessionId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, force }),
  }, callbacks, signal);
}

/**
 * Abandon the pending (unanswered) user turn so the answer can be edited and
 * resent. Removes the trailing user message from the durable transcript and
 * the graph checkpoint. `withdrawn: false` means there was nothing durable to
 * remove (the failed send never reached the backend) — still safe to edit.
 */
export async function withdrawResumeTurn(
  sessionId: string,
  message: string,
): Promise<{ ok: boolean; withdrawn: boolean }> {
  const res = await authFetch(`${API_BASE}/interview/withdraw/${sessionId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, force: false }),
  });
  if (!res.ok) {
    throw await readApiError(res);
  }
  return res.json();
}

export interface RAGEvalMetrics {
  faithfulness: number | null;
  answer_relevance: number | null;
  answer_correctness: number | null;
  per_question: { question_id: number; faithfulness: number; answer_relevance: number }[];
}

interface EndInterviewCallbacks {
  onProgress?: (message: string) => void;
  onRAGMetrics?: (data: RAGEvalMetrics) => void;
}

export async function endInterview(
  sessionId: string,
  answers: any[] | null = null,
  callbacks?: EndInterviewCallbacks,
  externalSignal?: AbortSignal,
): Promise<EndInterviewResponse> {
  const options: RequestInit = { method: "POST" };
  if (answers) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify({ answers });
  }
  return withSSETimeout<EndInterviewResponse>(async (signal) => {
    const res = await authFetch(`${API_BASE}/interview/end/${sessionId}`, {
      ...options,
      signal,
    });
    if (!res.ok) throw await readApiError(res);

    const contentType = res.headers.get("content-type") || "";
    if (!contentType.includes("text/event-stream")) {
      return res.json();
    }

    let result: EndInterviewResponse | null = null;
    let sawDone = false;
    let errorMessage: string | null = null;
    let streamRequestId = "";

    for await (const event of iterSSEFrames(res)) {
      if (!streamRequestId && typeof event.request_id === "string") streamRequestId = event.request_id;
      if (event.type === "eval_progress" && callbacks?.onProgress) {
        callbacks.onProgress(event.message);
      } else if (event.type === "rag_eval_metrics" && callbacks?.onRAGMetrics) {
        callbacks.onRAGMetrics(event.data);
      } else if (event.type === "complete") {
        result = event.data;
      } else if (event.type === "error") {
        errorMessage = event.message || "评估失败，请稍后重试";
      } else if (event.type === "done") {
        sawDone = true;
        if (event.terminal === "error" && !errorMessage) {
          errorMessage = "评估失败，请稍后重试";
        }
      }
    }

    const requestId = streamRequestId || requestIdOf(res);
    if (errorMessage) throw new SSETerminalError(errorMessage, "error", requestId);
    if (!sawDone) throw new SSETerminalError("评估连接提前关闭，未收到完成事件，请重试", "incomplete", requestId);
    if (result === null) throw new SSETerminalError("评估流结束但未收到结果", "error", requestId);
    return result;
  }, undefined, externalSignal);
}

export async function getReview(sessionId: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/interview/review/${sessionId}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

/**
 * Manually apply profile / SR / knowledge side-effects for an already-scored
 * session whose stats never landed. Idempotent on the server (meta.synced_at):
 * status is "synced" on first apply, "already_synced" if it was applied before.
 */
export async function syncSession(
  sessionId: string,
): Promise<{
  status: "synced" | "already_synced" | "sync_in_progress";
  synced_at?: string;
  claimed_at?: string;
}> {
  const res = await authFetch(`${API_BASE}/interview/sync/${sessionId}`, { method: "POST" });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getReferenceAnswer(
  topic: string,
  question: string,
  sessionId: string | null = null,
  questionId: number | string | null = null,
  force: boolean = false,
  mode: string = "full",
  callbacks?: SSECallbacks,
  signal?: AbortSignal,
): Promise<any> {
  return fetchSSE(`${API_BASE}/interview/reference-answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic, question, session_id: sessionId, question_id: questionId, force, mode }),
  }, callbacks, signal);
}

export async function getHistory(
  limit: number = 20,
  offset: number = 0,
  mode: string | null = null,
  topic: string | null = null,
  status: "completed" | "in_progress" | "all" = "completed",
): Promise<any> {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset), status });
  if (mode) params.set("mode", mode);
  if (topic) params.set("topic", topic);
  const res = await authFetch(`${API_BASE}/interview/history?${params}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getInterviewSession(sessionId: string, signal?: AbortSignal): Promise<any> {
  const res = await authFetch(`${API_BASE}/interview/session/${sessionId}`, { signal });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export interface DrillProgressPayload {
  current_index: number;
  partial_answers: Record<string | number, string>;
  hints: Record<string | number, any>;
}

// A slow debounce POST must not arrive after a newer explicit save/flush in
// the same tab, including when this session is immediately reopened.
const progressWrites = new Map<string, Promise<void>>();

export function saveDrillProgress(
  sessionId: string,
  payload: DrillProgressPayload,
  opts: { keepalive?: boolean } = {},
): Promise<void> {
  const write = async () => {
    const res = await authFetch(`${API_BASE}/interview/session/${sessionId}/progress`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      keepalive: opts.keepalive,
    });
    if (!res.ok) throw await readApiError(res);
  };
  const previous = progressWrites.get(sessionId);
  const next = previous ? previous.then(write, write) : write();
  progressWrites.set(sessionId, next);
  const release = () => { if (progressWrites.get(sessionId) === next) progressWrites.delete(sessionId); };
  void next.then(release, release);
  return next;
}

export async function deleteSession(sessionId: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/interview/session/${sessionId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getInterviewTopics(): Promise<any> {
  const res = await authFetch(`${API_BASE}/interview/topics`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Graph ──

export async function getGraphData(topic: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/graph/${encodeURIComponent(topic)}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Profile & Retrospective ──

export async function getProfile(): Promise<Profile> {
  const res = await authFetch(`${API_BASE}/profile`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function reviewTopicMemory(
  topic: string,
  memoryId: string,
  input: { status: "accepted" | "disputed"; note: string; expected_claim: string },
): Promise<void> {
  const res = await authFetch(
    `${API_BASE}/profile/topic-memories/${encodeURIComponent(topic)}/${encodeURIComponent(memoryId)}/review`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    },
  );
  if (!res.ok) throw await readApiError(res);
}

export async function getDueReviews(topic?: string): Promise<DueReview[]> {
  const url = topic
    ? `${API_BASE}/profile/due-reviews?topic=${encodeURIComponent(topic)}`
    : `${API_BASE}/profile/due-reviews`;
  const res = await authFetch(url);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function exportProfile(): Promise<any> {
  const res = await authFetch(`${API_BASE}/profile/export`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getTopicRetrospective(topic: string, callbacks?: SSECallbacks, signal?: AbortSignal): Promise<any> {
  return fetchSSE(`${API_BASE}/profile/topic/${encodeURIComponent(topic)}/retrospective`, {
    method: "POST",
  }, callbacks, signal);
}

export async function getTopicHistory(topic: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/profile/topic/${encodeURIComponent(topic)}/history`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Knowledge management ──

function encodeKnowledgeRelPath(filename: string): string {
  return filename
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

export async function getCoreKnowledge(topic: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/core`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export interface HiddenBuiltinFile {
  filename: string;
  size: number;
}

export async function getHiddenBuiltins(topic: string): Promise<{ items: HiddenBuiltinFile[] }> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/hidden-builtins`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function restoreCoreKnowledge(
  topic: string,
  filename: string,
  expectedVersion?: string,
): Promise<{ status: string; filename: string; task_id?: string | null }> {
  const res = await authFetch(
    `${API_BASE}/knowledge/${encodeURIComponent(topic)}/core/${encodeKnowledgeRelPath(filename)}/restore`,
    {
      method: "POST",
      headers: expectedVersion ? { "If-Match": expectedVersion } : undefined,
    },
  );
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export const MAX_INLINE_CORE_FILE_BYTES = 768 * 1024;
export const DEFAULT_CORE_PREVIEW_LIMIT = 200_000;

/** Fetch one knowledge file body. Falls back to windowed preview when a file exceeds inline limit (413). */
export async function getCoreKnowledgeFile(
  topic: string,
  filename: string,
  range?: { offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<any> {
  const baseUrl = `${API_BASE}/knowledge/${encodeURIComponent(topic)}/core/${encodeKnowledgeRelPath(filename)}`;
  const qs = new URLSearchParams();
  if (range?.offset != null) qs.set("offset", String(range.offset));
  if (range?.limit != null) qs.set("limit", String(range.limit));
  const url = qs.toString() ? `${baseUrl}?${qs.toString()}` : baseUrl;
  const res = await authFetch(url, { signal });
  if (!range && res.status === 413) {
    const previewRes = await authFetch(`${baseUrl}?offset=0&limit=${DEFAULT_CORE_PREVIEW_LIMIT}`, { signal });
    if (!previewRes.ok) throw await readApiError(previewRes);
    const previewData = await previewRes.json();
    return { ...previewData, truncated: true };
  }
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function downloadCoreKnowledgeRaw(topic: string, filename: string): Promise<void> {
  const res = await authFetch(
    `${API_BASE}/knowledge/${encodeURIComponent(topic)}/core/${encodeKnowledgeRelPath(filename)}/raw`,
  );
  if (!res.ok) throw await readApiError(res);
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(objectUrl);
}

export async function updateCoreKnowledge(
  topic: string,
  filename: string,
  content: string,
  expectedVersion?: string,
): Promise<any> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/core/${encodeKnowledgeRelPath(filename)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, expected_version: expectedVersion }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function deleteCoreKnowledge(
  topic: string,
  filename: string,
  expectedVersion?: string,
): Promise<any> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/core/${encodeKnowledgeRelPath(filename)}`, {
    method: "DELETE",
    headers: expectedVersion ? { "If-Match": expectedVersion } : undefined,
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function createCoreKnowledge(topic: string, filename: string, content: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/core`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename, content }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export interface UploadSavedItem {
  saved_as: string;
  original_name?: string;
  renamed?: boolean;
}

export interface UploadCoreKnowledgeResponse {
  ok: boolean;
  saved: (string | UploadSavedItem)[];
  saved_items?: UploadSavedItem[];
  items?: UploadSavedItem[];
  skipped: string[];
  rejected: string[];
}

export async function uploadCoreKnowledgeFiles(topic: string, files: File[]): Promise<UploadCoreKnowledgeResponse> {
  const form = new FormData();
  for (const f of files) form.append("files", f);
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/upload`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function generateKnowledge(topic: string, callbacks?: SSECallbacks, signal?: AbortSignal): Promise<any> {
  return fetchSSE(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/generate`, {
    method: "POST",
  }, callbacks, signal);
}

export interface RebuildTaskSubmission {
  ok: boolean;
  task_id: string;
  topic: string;
  file_count: number;
  message: string;
  submitted?: boolean;
  status?: string;
  reason?: string;
}

export interface RebuildAllSubmission {
  ok: boolean;
  total: number;
  submitted_count?: number;
  deduplicated_count?: number;
  tasks: { task_id: string; topic: string; file_count: number; submitted?: boolean; reason?: string }[];
  message: string;
}

export interface RebuildTaskStatus {
  task_id: string;
  user_id: string;
  topic: string;
  topic_name?: string;
  label: string;
  state: "pending" | "running" | "completed" | "failed";
  submitted_at: number;
  started_at: number;
  finished_at: number;
  file_count: number;
  retry_count: number;
  max_retries?: number;
  error: string;
  message: string;
  progress_done: number;
  progress_total: number;
  queue_position?: number | null;
  is_initial_seed_build?: boolean;
  origin_request_id?: string | null;
  request_id?: string | null;
}

/** Submit a single-topic rebuild (incremental by default; force=true wipes and re-embeds everything). */
export async function rebuildTopicIndex(topic: string, force = false): Promise<RebuildTaskSubmission> {
  const query = force ? "?force=true" : "";
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/rebuild${query}`, {
    method: "POST",
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

/** Submit rebuilds for all topics. Returns immediately with the list of task_ids. */
export async function rebuildAllIndices(): Promise<RebuildAllSubmission> {
  const res = await authFetch(`${API_BASE}/knowledge/rebuild-all`, { method: "POST" });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

/** Fetch all rebuild task statuses for the current user (newest first). */
export async function getRebuildStatus(): Promise<{ tasks: RebuildTaskStatus[] }> {
  const res = await authFetch(`${API_BASE}/knowledge/rebuild-status`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getHighFreq(topic: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/high_freq`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function updateHighFreq(
  topic: string,
  content: string,
  expectedVersion?: string,
): Promise<any> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/high_freq`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, expected_version: expectedVersion }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export type KnowledgeIndexState = "ready" | "building" | "queued" | "failed";

export interface KnowledgeStats {
  topic: string;
  file_count: number;
  total_chars: number;
  chunk_count: number;
  last_any_update_at: number;
  last_updated?: number;
  builtin_updated_at?: number;
  last_evolved_at: number;
  last_evolved_file: string;
  evolution_count: number;
  last_high_freq_at: number;
  high_freq_size: number;
  index_state?: KnowledgeIndexState;
  is_shared_seed?: boolean;
  queue_position?: number | null;
  last_error_request_id?: string | null;
  is_initial_seed_build?: boolean;
}

export async function getKnowledgeStats(topic: string): Promise<KnowledgeStats> {
  const res = await authFetch(`${API_BASE}/knowledge/${encodeURIComponent(topic)}/stats`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export interface ChunkCounts {
  counts: Record<string, number>;
  total: number;
}

export async function getChunkCounts(): Promise<ChunkCounts> {
  const res = await authFetch(`${API_BASE}/knowledge/chunk-counts`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export interface KnowledgeTopicOverview extends KnowledgeStats {
  name: string;
  icon?: string;
  enabled: boolean;
}

export interface KnowledgeOverviewSummary {
  total_topics: number;
  enabled_topics: number;
  total_files: number;
  total_chars: number;
  total_chunks: number;
  total_evolutions: number;
}

export interface KnowledgeOverviewResponse {
  topics: Record<string, KnowledgeTopicOverview>;
  summary: KnowledgeOverviewSummary;
  is_shared_seed?: boolean;
}

export async function getKnowledgeOverview(): Promise<KnowledgeOverviewResponse> {
  const res = await authFetch(`${API_BASE}/knowledge/overview`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Favorites ──

export async function addFavorite(data: any): Promise<any> {
  const res = await authFetch(`${API_BASE}/favorites`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

interface FavoritesParams {
  topic?: string;
  tag?: string;
  sort_by?: string;
  sort_order?: string;
  limit?: number | string;
  offset?: number | string;
}

export async function getFavorites(params: FavoritesParams = {}): Promise<any> {
  const qs = new URLSearchParams();
  if (params.topic) qs.set("topic", params.topic);
  if (params.tag) qs.set("tag", params.tag);
  if (params.sort_by) qs.set("sort_by", params.sort_by);
  if (params.sort_order) qs.set("sort_order", params.sort_order);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const res = await authFetch(`${API_BASE}/favorites?${qs}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function updateFavorite(id: string, data: any): Promise<any> {
  const res = await authFetch(`${API_BASE}/favorites/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function deleteFavorite(id: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/favorites/${id}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getFavoriteTags(): Promise<any> {
  const res = await authFetch(`${API_BASE}/favorites/tags`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function exportFavorites(format: string, ids: string[] | null = null, topic: string | null = null): Promise<Response> {
  const res = await authFetch(`${API_BASE}/favorites/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ format, ids, topic }),
  });
  if (!res.ok) throw await readApiError(res);
  return res;
}

// ── Algorithm Solver ──

export async function solveAlgorithm(problemText: string, language: string = "python", sourceUrl: string = "", callbacks?: SSECallbacks, signal?: AbortSignal): Promise<any> {
  return fetchSSE(`${API_BASE}/algorithm/solve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ problem_text: problemText, language, source_url: sourceUrl }),
  }, callbacks, signal);
}

export async function chatAlgorithm(sessionId: string, message: string, callbacks?: SSECallbacks, signal?: AbortSignal): Promise<any> {
  return fetchSSE(`${API_BASE}/algorithm/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, message }),
  }, callbacks, signal);
}

export async function saveAlgorithmCard(sessionId: string, title: string, difficulty: string = "", tags: string[] = [], note: string = ""): Promise<any> {
  const res = await authFetch(`${API_BASE}/algorithm/save`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, title, difficulty, tags, note }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

interface AlgorithmCardsParams {
  difficulty?: string;
  tag?: string;
  search?: string;
  sort_by?: string;
  sort_order?: string;
  limit?: number | string;
  offset?: number | string;
}

export async function getAlgorithmCards(params: AlgorithmCardsParams = {}): Promise<any> {
  const qs = new URLSearchParams();
  if (params.difficulty) qs.set("difficulty", params.difficulty);
  if (params.tag) qs.set("tag", params.tag);
  if (params.search) qs.set("search", params.search);
  if (params.sort_by) qs.set("sort_by", params.sort_by);
  if (params.sort_order) qs.set("sort_order", params.sort_order);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const res = await authFetch(`${API_BASE}/algorithm/cards?${qs}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getAlgorithmCard(id: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/algorithm/cards/${id}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function updateAlgorithmCard(id: string, data: any): Promise<any> {
  const res = await authFetch(`${API_BASE}/algorithm/cards/${id}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function deleteAlgorithmCard(id: string): Promise<any> {
  const res = await authFetch(`${API_BASE}/algorithm/cards/${id}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getAlgorithmTags(): Promise<any> {
  const res = await authFetch(`${API_BASE}/algorithm/tags`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function exportAlgorithmCards(format: string, ids: string[] | null = null, difficulty: string | null = null): Promise<Response> {
  const res = await authFetch(`${API_BASE}/algorithm/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ format, ids, difficulty }),
  });
  if (!res.ok) throw await readApiError(res);
  return res;
}

// ── RAG Metrics ──

export interface RAGMetricsRecord {
  id: number;
  session_id: string;
  topic: string;
  stage: string;
  // question_gen stage (retrieval health gauges)
  relevance: number | null;
  coverage: number | null;
  diversity: number | null;
  // legacy columns kept for historical rows (older question_gen records):
  // `discrimination` was superseded by `coverage`; context_* predate both.
  discrimination: number | null;
  context_relevance: number | null;
  context_precision: number | null;
  context_recall: number | null;
  // answer_eval stage (generation-side, LLM-judged)
  faithfulness: number | null;
  answer_relevance: number | null;
  answer_correctness: number | null;
  chunk_count: number | null;
  detail: Record<string, any>;
  created_at: string;
}

export async function getRAGMetrics(params: {
  topic?: string;
  stage?: string;
  limit?: number;
  offset?: number;
} = {}): Promise<RAGMetricsRecord[]> {
  const qs = new URLSearchParams();
  if (params.topic) qs.set("topic", params.topic);
  if (params.stage) qs.set("stage", params.stage);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const res = await authFetch(`${API_BASE}/interview/rag-metrics?${qs}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getSessionRAGMetrics(sessionId: string): Promise<RAGMetricsRecord[]> {
  const res = await authFetch(`${API_BASE}/interview/rag-metrics/${sessionId}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

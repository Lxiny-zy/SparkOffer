import { API_BASE, authFetch, iterSSEFrames, readApiError, requestIdOf } from "./client";
import { SSETerminalError, withSSETimeout } from "./sse";

export type KnowledgeTrainingMode = "random" | "high_freq";
export type KnowledgeTrainingDepth = "basic" | "understand" | "interview_expression";

export interface KnowledgeTrainingSourceRef {
  filename: string;
  header_path?: string;
}

export type Familiarity = "known" | "uncertain" | "unknown";

export interface KnowledgeCardSrState {
  interval_days?: number;
  ease_factor?: number;
  repetitions?: number;
  next_review?: string;
  last_score?: number;
  last_reviewed_at?: string | null;
}

export interface KnowledgeCardFollowUp {
  id: string;
  question: string;
  answer: string;
  created_at: string;
}

export interface KnowledgeTrainingCard {
  id: string;
  topic: string;
  title: string;
  knowledge: string;
  example: string;
  question: string;
  answer: string;
  // Optional memory hook (口诀/类比) — absent or empty when the LLM skipped it.
  mnemonic?: string;
  tags: string[];
  source_refs: KnowledgeTrainingSourceRef[];
  // Present on persisted/reviewed cards (absent on freshly-streamed ones).
  familiarity?: Familiarity | "";
  next_review?: string | null;
  last_reviewed_at?: string | null;
  review_count?: number;
  sr_state?: KnowledgeCardSrState | null;
  depth?: KnowledgeTrainingDepth;
  // Set on cards generated in aggregated (resume) mode.
  resume_link?: ResumeLink | null;
  // Persisted brief follow-up Q&A notes attached to this card.
  follow_ups?: KnowledgeCardFollowUp[];
}

/** Which resume item / knowledge point a card was generated for. */
export interface ResumeLink {
  anchor_id: string;
  anchor_title: string;
  point_id: string;
  point_name: string;
  priority: ResumePointPriority;
  /** True when the card's source is an AI-written note in the 简历补充知识 module. */
  ai_supplement?: boolean;
}

export type CardOrigin = "resume";
export type ResumePointPriority = "high" | "medium" | "low";
export type BindingMethod = "verified" | "lexical" | "ai_supplement" | "mixed" | "none";

/** Knowledge module that holds AI-written notes for resume gap points. */
export const RESUME_SUPPLEMENT_TOPIC = "resume_gaps";
/** Backend cap on gap points handled by one supplement run. */
export const MAX_SUPPLEMENT_POINTS = 12;

export interface ResumeIndexBinding {
  topic: string;
  topic_name: string;
  filename: string;
  header_path: string;
  score: number;
}

export interface ResumeCardStats {
  cards: number;
  known: number;
  due: number;
}

export interface ResumeIndexPoint {
  id: string;
  name: string;
  priority: ResumePointPriority;
  why: string;
  keywords: string[];
  bindings: ResumeIndexBinding[];
  binding_method: BindingMethod;
  card_stats: ResumeCardStats;
}

export interface ResumeIndexAnchor {
  id: string;
  title: string;
  kind: "project" | "experience" | "skill" | "education";
  evidence: string;
  points: ResumeIndexPoint[];
}

export interface ResumeIndexStats {
  anchors: number;
  points: number;
  bound_points: number;
  gap_points: number;
  bound_sections: number;
  topics: Record<string, { name: string; points: number }>;
}

export interface ResumeIndex {
  version: number;
  resume: { filename: string; sha256: string; chars: number };
  candidate_summary: string;
  target_roles: string[];
  anchors: ResumeIndexAnchor[];
  binding_method: BindingMethod;
  warnings: string[];
  stats: ResumeIndexStats;
  card_totals: ResumeCardStats;
}

export type ResumeIndexBuildStatus = "idle" | "building" | "succeeded" | "failed";

export interface ResumeIndexState {
  resume: { filename: string } | null;
  build: {
    status: ResumeIndexBuildStatus;
    error: string;
    started_at: string | null;
    kind?: "build" | "supplement" | null;
  };
  built_at: string | null;
  stale: { resume_changed: boolean; knowledge_changed: boolean };
  index: ResumeIndex | null;
}

export interface ResumeCardsPayload {
  count: number;
  depth: KnowledgeTrainingDepth;
  anchor_id?: string;
  point_id?: string;
  seed?: string;
}

export interface KnowledgeTrainingAvailabilityItem {
  name: string;
  icon?: string;
  enabled?: boolean;
  file_count: number;
  chunk_count: number;
  available: boolean;
  due_count?: number;
  saved_count?: number;
}

export interface KnowledgeTrainingAvailability {
  topics: Record<string, KnowledgeTrainingAvailabilityItem>;
}

export interface KnowledgeTrainingCardsPayload {
  topic: string;
  count: number;
  mode: KnowledgeTrainingMode;
  depth: KnowledgeTrainingDepth;
  seed?: string;
}

export interface KnowledgeTrainingCardsResult {
  cards: KnowledgeTrainingCard[];
  total: number;
  seed: string;
}

interface KnowledgeTrainingCallbacks {
  onProgress?: (message: string) => void;
  onCard?: (card: KnowledgeTrainingCard) => void;
}

export async function getKnowledgeTrainingAvailability(): Promise<KnowledgeTrainingAvailability> {
  const res = await authFetch(`${API_BASE}/knowledge-training/availability`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function generateKnowledgeTrainingCards(
  payload: KnowledgeTrainingCardsPayload,
  callbacks?: KnowledgeTrainingCallbacks,
  externalSignal?: AbortSignal,
): Promise<KnowledgeTrainingCardsResult> {
  return streamCardGeneration("/knowledge-training/cards", payload, payload.seed, callbacks, externalSignal);
}

/** Aggregated mode: generate cards from the resume knowledge index. */
export async function generateResumeCards(
  payload: ResumeCardsPayload,
  callbacks?: KnowledgeTrainingCallbacks,
  externalSignal?: AbortSignal,
): Promise<KnowledgeTrainingCardsResult> {
  return streamCardGeneration("/knowledge-training/resume-cards", payload, payload.seed, callbacks, externalSignal);
}

async function streamCardGeneration(
  path: string,
  payload: object,
  seed: string | undefined,
  callbacks?: KnowledgeTrainingCallbacks,
  externalSignal?: AbortSignal,
): Promise<KnowledgeTrainingCardsResult> {
  return withSSETimeout(async (signal) => {
    const res = await authFetch(`${API_BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    });
    if (!res.ok) throw await readApiError(res);

    const streamedCards: KnowledgeTrainingCard[] = [];
    let result: KnowledgeTrainingCardsResult | null = null;
    let sawDone = false;
    let errorMessage: string | null = null;
    let streamRequestId = "";
    for await (const event of iterSSEFrames(res)) {
      if (!streamRequestId && typeof event.request_id === "string") streamRequestId = event.request_id;
      if (event.type === "progress") callbacks?.onProgress?.(event.message);
      else if (event.type === "card") {
        streamedCards.push(event.data);
        callbacks?.onCard?.(event.data);
      } else if (event.type === "complete") {
        result = event.data;
      } else if (event.type === "error") {
        errorMessage = event.message || "训练卡片生成失败";
      } else if (event.type === "done") {
        sawDone = true;
        if (event.terminal === "error" && !errorMessage) errorMessage = "训练卡片生成失败";
      }
    }

    const requestId = streamRequestId || requestIdOf(res);
    if (errorMessage) throw new SSETerminalError(errorMessage, "error", requestId);
    if (!sawDone) throw new SSETerminalError("训练卡片连接提前关闭，未收到完成事件，请重试", "incomplete", requestId);
    if (result) return result;
    if (streamedCards.length > 0) {
      return { cards: streamedCards, total: streamedCards.length, seed: seed || "" };
    }
    throw new SSETerminalError("训练卡片生成失败：未收到结果", "error", requestId);
  }, undefined, externalSignal);
}

export async function getResumeIndex(): Promise<ResumeIndexState> {
  const res = await authFetch(`${API_BASE}/knowledge-training/resume-index`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

/**
 * Start (or re-attach to) the resume index build and follow its progress.
 * The build runs server-side; aborting this stream does not cancel it.
 */
export async function buildResumeIndex(
  callbacks?: ResumeIndexJobCallbacks,
  externalSignal?: AbortSignal,
): Promise<void> {
  await followResumeIndexJob("/knowledge-training/resume-index/build", undefined, "简历索引构建失败", callbacks, externalSignal);
}

export interface ResumeSupplementResult {
  written: string[];
  failed: string[];
  stats: ResumeIndexStats;
}

/**
 * AI-write knowledge notes for gap points (all gaps when `pointIds` is omitted;
 * the backend handles at most MAX_SUPPLEMENT_POINTS per run, by priority).
 * Runs server-side like a build; aborting this stream does not cancel it.
 */
export async function supplementResumeGaps(
  pointIds?: string[],
  callbacks?: ResumeIndexJobCallbacks,
  externalSignal?: AbortSignal,
): Promise<ResumeSupplementResult | null> {
  const body = pointIds && pointIds.length > 0 ? { point_ids: pointIds } : {};
  return followResumeIndexJob<ResumeSupplementResult>(
    "/knowledge-training/resume-index/supplement", body, "知识缺口补写失败", callbacks, externalSignal,
  );
}

interface ResumeIndexJobCallbacks {
  onProgress?: (message: string) => void;
}

/** Start (or attach to) a server-side resume index job and follow its SSE progress. */
async function followResumeIndexJob<T = unknown>(
  path: string,
  body: object | undefined,
  failure: string,
  callbacks?: ResumeIndexJobCallbacks,
  externalSignal?: AbortSignal,
): Promise<T | null> {
  return withSSETimeout(async (signal) => {
    const res = await authFetch(`${API_BASE}${path}`, {
      method: "POST",
      ...(body === undefined
        ? {}
        : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
      signal,
    });
    if (!res.ok) throw await readApiError(res, failure);
    let completed = false;
    let result: T | null = null;
    let errorMessage: string | null = null;
    let streamRequestId = "";
    for await (const event of iterSSEFrames(res)) {
      if (!streamRequestId && typeof event.request_id === "string") streamRequestId = event.request_id;
      if (event.type === "progress") callbacks?.onProgress?.(event.message);
      else if (event.type === "complete") {
        completed = true;
        result = (event.data ?? null) as T | null;
      } else if (event.type === "error") errorMessage = event.message || failure;
    }
    const requestId = streamRequestId || requestIdOf(res);
    if (errorMessage) throw new SSETerminalError(errorMessage, "error", requestId);
    if (!completed) throw new SSETerminalError("进度连接已断开，任务仍在后台进行，请稍后刷新查看", "incomplete", requestId);
    return result;
  }, undefined, externalSignal);
}

export async function getDueKnowledgeCards(
  topic?: string,
  origin?: CardOrigin,
  signal?: AbortSignal,
): Promise<{ cards: KnowledgeTrainingCard[]; total: number }> {
  const params = new URLSearchParams();
  if (topic) params.set("topic", topic);
  if (origin) params.set("origin", origin);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await authFetch(`${API_BASE}/knowledge-training/due${qs}`, { signal });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getSavedKnowledgeCards(
  topic?: string,
  familiarity?: Familiarity,
  origin?: CardOrigin,
  signal?: AbortSignal,
  depth?: KnowledgeTrainingDepth,
): Promise<{ items: KnowledgeTrainingCard[]; total: number }> {
  const params = new URLSearchParams();
  if (topic) params.set("topic", topic);
  if (familiarity) params.set("familiarity", familiarity);
  if (depth) params.set("depth", depth);
  if (origin) params.set("origin", origin);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await authFetch(`${API_BASE}/knowledge-training/cards/saved${qs}`, { signal });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function reviewKnowledgeCard(
  cardId: string,
  familiarity: Familiarity,
): Promise<{ card: KnowledgeTrainingCard }> {
  const res = await authFetch(`${API_BASE}/knowledge-training/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ card_id: cardId, familiarity }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function deleteKnowledgeCard(
  cardId: string,
): Promise<{ deleted: boolean; card_id: string }> {
  const res = await authFetch(
    `${API_BASE}/knowledge-training/cards/${encodeURIComponent(cardId)}`,
    { method: "DELETE" },
  );
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function clearKnowledgeCards(options: {
  topic?: string;
  origin?: CardOrigin;
  scope?: "all";
}): Promise<{ deleted: number }> {
  const params = new URLSearchParams();
  if (options.scope === "all") params.set("scope", "all");
  else if (options.origin) params.set("origin", options.origin);
  else if (options.topic) params.set("topic", options.topic);
  const qs = params.toString() ? `?${params.toString()}` : "";
  const res = await authFetch(`${API_BASE}/knowledge-training/cards${qs}`, {
    method: "DELETE",
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

interface CardFollowUpCallbacks {
  onDelta?: (delta: string) => void;
  onProgress?: (message: string) => void;
}

export async function askCardFollowUp(
  cardId: string,
  question: string,
  callbacks?: CardFollowUpCallbacks,
  externalSignal?: AbortSignal,
): Promise<{ followup: KnowledgeCardFollowUp; card: KnowledgeTrainingCard }> {
  return withSSETimeout(async (signal) => {
    const res = await authFetch(
      `${API_BASE}/knowledge-training/cards/${encodeURIComponent(cardId)}/followup`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question }),
        signal,
      },
    );
    if (!res.ok) throw await readApiError(res, "追问发送失败");

    let result: { followup: KnowledgeCardFollowUp; card: KnowledgeTrainingCard } | null = null;
    let sawDone = false;
    let errorMessage: string | null = null;
    let streamRequestId = "";
    for await (const event of iterSSEFrames(res)) {
      if (!streamRequestId && typeof event.request_id === "string") streamRequestId = event.request_id;
      if (event.type === "content" && typeof event.delta === "string") {
        callbacks?.onDelta?.(event.delta);
      } else if (event.type === "progress" && typeof event.message === "string") {
        callbacks?.onProgress?.(event.message);
      } else if (event.type === "complete" && event.data) {
        result = event.data as { followup: KnowledgeCardFollowUp; card: KnowledgeTrainingCard };
      } else if (event.type === "error") {
        errorMessage = event.message || "追问回复失败";
      } else if (event.type === "done") {
        sawDone = true;
        if (event.terminal === "error" && !errorMessage) errorMessage = "追问回复失败";
      }
    }
    const requestId = streamRequestId || requestIdOf(res);
    if (errorMessage) throw new SSETerminalError(errorMessage, "error", requestId);
    if (!sawDone || !result) {
      throw new SSETerminalError("追问连接提前关闭，未收到完整回复，请重试", "incomplete", requestId);
    }
    return result;
  }, undefined, externalSignal);
}

export async function deleteCardFollowUp(
  cardId: string,
  followupId: string,
): Promise<{ card: KnowledgeTrainingCard }> {
  const res = await authFetch(
    `${API_BASE}/knowledge-training/cards/${encodeURIComponent(cardId)}/followup/${encodeURIComponent(followupId)}`,
    { method: "DELETE" },
  );
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

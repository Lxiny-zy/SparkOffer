import type { RagEvalKind, RagRetrievalMode } from "@/api/ragEval";
import { safeStorageGet, safeStorageRemove, safeStorageSet } from "@/lib/utils";

export const ACTIVE_RAG_EVAL_KEY_PREFIX = "sparkoffer.active-rag-eval";
export const EVAL_POLL_INITIAL_DELAY_MS = 1500;
export const EVAL_POLL_MAX_DELAY_MS = 15000;
export const EVAL_POLL_MAX_CONSECUTIVE_FAILURES = 5;

export interface RagEvalRequestSnapshot {
  topic: string;
  eval_kind: RagEvalKind;
  retrieval_mode: RagRetrievalMode;
  judge_mode: "standard" | "full";
  n_questions: number;
}

export interface ActiveRagEval extends RagEvalRequestSnapshot {
  user_id: string;
  job_id: string;
  state?: "active";
  owner_token?: string;
}

export interface PendingRagEval extends RagEvalRequestSnapshot {
  user_id: string;
  state: "starting";
  owner_token: string;
  created_at: number;
}

export interface RagEvalStorageScope {
  userId: string;
  key: string;
}

/** Keep local evaluation state private to an authenticated account. */
export function createRagEvalStorageScope(userId: string | null | undefined): RagEvalStorageScope | null {
  if (typeof userId !== "string" || !userId.trim()) return null;
  let encodedUserId: string;
  try {
    encodedUserId = encodeURIComponent(userId);
  } catch {
    return null;
  }
  return {
    userId,
    key: `${ACTIVE_RAG_EVAL_KEY_PREFIX}:${encodedUserId}`,
  };
}

export function isSameRagEvalStorageScope(
  current: RagEvalStorageScope | null,
  expected: RagEvalStorageScope,
): boolean {
  return current?.userId === expected.userId && current.key === expected.key;
}

export function parseRagEvalSnapshot(record: Record<string, unknown>): RagEvalRequestSnapshot | null {
  if (typeof record.topic !== "string" || !record.topic.trim()) return null;
  const evalKind = record.eval_kind === "synthetic_e2e" ? "synthetic_e2e" : "frozen_retrieval";
  const retrievalMode = record.retrieval_mode === "atomic_dense" ? "atomic_dense" : "production_replay";
  const judgeMode = record.judge_mode === "full" ? "full" : "standard";
  const nQuestions = typeof record.n_questions === "number" && Number.isInteger(record.n_questions)
    && record.n_questions >= 1 && record.n_questions <= 50
    ? record.n_questions
    : 20;
  return {
    topic: record.topic.trim(),
    eval_kind: evalKind,
    retrieval_mode: retrievalMode,
    judge_mode: judgeMode,
    n_questions: nQuestions,
  };
}

export function parseActiveRagEval(raw: string, expectedUserId: string): ActiveRagEval | null {
  try {
    const value: unknown = JSON.parse(raw);
    if (!value || typeof value !== "object") return null;
    const record = value as Record<string, unknown>;
    if (record.user_id !== expectedUserId) return null;
    if (
      typeof record.job_id !== "string"
      || !record.job_id.trim()
      || record.job_id.length > 128
    ) return null;
    const snapshot = parseRagEvalSnapshot(record);
    if (!snapshot) return null;
    return {
      ...snapshot,
      user_id: expectedUserId,
      job_id: record.job_id.trim(),
      state: "active",
      owner_token: typeof record.owner_token === "string" ? record.owner_token : undefined,
    };
  } catch {
    return null;
  }
}

export function parsePendingRagEval(raw: string, expectedUserId: string): PendingRagEval | null {
  try {
    const value: unknown = JSON.parse(raw);
    if (!value || typeof value !== "object") return null;
    const record = value as Record<string, unknown>;
    if (record.user_id !== expectedUserId) return null;
    if (
      record.state !== "starting"
      || typeof record.owner_token !== "string"
      || !record.owner_token
    ) return null;
    const snapshot = parseRagEvalSnapshot(record);
    if (!snapshot) return null;
    return {
      ...snapshot,
      user_id: expectedUserId,
      state: "starting",
      owner_token: record.owner_token,
      created_at: typeof record.created_at === "number" ? record.created_at : Date.now(),
    };
  } catch {
    return null;
  }
}

export function createEvalOwnerToken(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  }
}

export function persistPendingRagEval(scope: RagEvalStorageScope, pending: PendingRagEval): boolean {
  if (pending.user_id !== scope.userId) return false;
  return safeStorageSet(scope.key, JSON.stringify(pending));
}

export function promotePendingRagEval(
  scope: RagEvalStorageScope,
  ownerToken: string,
  jobId: string,
  snapshot: RagEvalRequestSnapshot,
  pendingWasPersisted: boolean,
): boolean {
  const active: ActiveRagEval = {
    ...snapshot,
    user_id: scope.userId,
    job_id: jobId,
    state: "active",
    owner_token: ownerToken,
  };
  if (!pendingWasPersisted) {
    // Current-tab polling still works when storage is unavailable.
    safeStorageSet(scope.key, JSON.stringify(active));
    return true;
  }
  try {
    const raw = safeStorageGet(scope.key);
    if (!raw) return false;
    const pending = parsePendingRagEval(raw, scope.userId);
    if (pending?.owner_token === ownerToken) {
      // Keep ownership in the current tab even if the durable promotion failed.
      safeStorageSet(scope.key, JSON.stringify(active));
      return true;
    }
    const existing = parseActiveRagEval(raw, scope.userId);
    return existing?.owner_token === ownerToken && existing.job_id === jobId;
  } catch {
    return true;
  }
}

export function clearPendingRagEval(scope: RagEvalStorageScope, ownerToken: string): void {
  try {
    const raw = safeStorageGet(scope.key);
    if (!raw) return;
    if (parsePendingRagEval(raw, scope.userId)?.owner_token === ownerToken) {
      safeStorageRemove(scope.key);
    }
  } catch {
    // Storage can be unavailable in private/restricted browser contexts.
  }
}

export function getActiveRagEvalForOwner(scope: RagEvalStorageScope, ownerToken: string): ActiveRagEval | null {
  try {
    const raw = safeStorageGet(scope.key);
    if (!raw) return null;
    const active = parseActiveRagEval(raw, scope.userId);
    return active?.owner_token === ownerToken ? active : null;
  } catch {
    return null;
  }
}

export function clearActiveRagEval(scope: RagEvalStorageScope, expectedJobId?: string): void {
  try {
    if (expectedJobId) {
      const raw = safeStorageGet(scope.key);
      if (!raw) return;
      const active = parseActiveRagEval(raw, scope.userId);
      if (!active || active.job_id !== expectedJobId) return;
    }
    safeStorageRemove(scope.key);
  } catch {
    // Storage can be unavailable in private/restricted browser contexts.
  }
}

import { API_BASE, authFetch, readApiError } from "./client";

// Owner-only diagnostics. Mirrors backend/routers/diagnostics.py — see that
// module for why the health snapshot and the error log are separate concerns.

export interface DiagnosticsErrorItem {
  seq: number;
  ts: number;
  ts_iso: string;
  level: string;
  logger_name: string;
  message: string;
  request_id: string;
  user_id: string;
  route: string;
  method: string;
  stage: string;
  status: number | null;
  error_type: string;
  traceback_tail: string;
  extra: Record<string, unknown>;
}

export interface DiagnosticsErrorStats {
  buffered: number;
  capacity: number;
  observed_total: number;
  window_seconds: number;
  in_window: number;
  by_level: Record<string, number>;
  top_routes: [string, number][];
  by_type_lifetime: [string, number][];
  newest_ts: number | null;
}

export interface RebuildItem {
  user_id: string;
  topic: string;
  reason: string;
  status: "pending" | "failed";
  attempts: number;
  last_error: string;
  updated_at: number;
  updated_at_iso: string;
  origin_request_id?: string | null;
  request_id?: string | null;
}

export interface SharedSeedCollection {
  name: string;
  topic_dir: string;
  points: number;
}

export interface SharedSeedSummary {
  shared_users: number;
  legacy_users: number;
  collections: SharedSeedCollection[];
  corpus_cache_bytes: number;
  error?: string;
}

export interface LexicalCacheSummary {
  entries: number;
  seed_entries: number;
  total_chars: number;
  estimated_bytes: number;
  hits: number;
  misses: number;
  busy_skips: number;
  corpus_limit_skips: number;
  error?: string;
}

export interface EmbeddingRuntimeSummary {
  concurrency: number;
  background_concurrency: number;
  channel_concurrency: number;
  user_concurrency: number;
  embed_num_workers: number;
  embed_batch_size: number;
  effective_index_workers: number;
  active: number;
  background_active: number;
  waiters: number;
  recent_builds: Record<string, unknown>[];
  error?: string;
}

/** LLM token ledger rollup. `token_hit_rate` is null when the gateway never
 *  reported cached-token counts — that is "unmeasured", NOT a 0% cache hit, and
 *  the UI must render the two differently. See backend/storage/llm_usage_store.py. */
export interface LlmUsageSummary {
  available: boolean;
  window_hours: number;
  calls: number;
  tokens: { input: number; output: number; reasoning: number; cache_read: number };
  prefix_cache: {
    calls_total: number;
    calls_reported: number;
    provider_reports_cache: boolean;
    reported_input_tokens: number;
    cache_read_tokens: number;
    token_hit_rate: number | null;
  };
  by_stage: {
    stage: string;
    calls: number;
    input_tokens: number;
    output_tokens: number;
    cache_read_tokens: number;
    avg_latency_ms: number | null;
  }[];
}

/** Sections are independently fault-isolated server-side, so any one may be an
 *  `{ error }` object while the rest render. Kept loose on purpose. */
export interface DiagnosticsSummary {
  process?: Record<string, any>;
  disk?: Record<string, any>;
  database?: Record<string, any>;
  maintenance?: Record<string, any>;
  channels?: Record<string, any>;
  circuit_breakers?: Record<string, any>;
  embedding_queue?: Record<string, any>;
  cache?: Record<string, any>;
  index_cache?: { cached?: number; keys?: string[]; error?: string };
  vector_store?: Record<string, any>;
  shared_seed?: SharedSeedSummary;
  lexical_cache?: LexicalCacheSummary;
  embedding_runtime?: EmbeddingRuntimeSummary;
  ai_runtime?: Record<string, any>;
  llm_usage?: LlmUsageSummary & { error?: string };
  rebuilds?: Record<string, any>;
  errors?: DiagnosticsErrorStats & { error?: string };
  [key: string]: any;
}

async function getJSON<T>(path: string): Promise<T> {
  const res = await authFetch(`${API_BASE}/diagnostics${path}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export function fetchDiagnosticsSummary(): Promise<DiagnosticsSummary> {
  return getJSON<DiagnosticsSummary>("/summary");
}

export function fetchDiagnosticsErrors(params: {
  requestId?: string;
  level?: string;
  route?: string;
  sinceMinutes?: number;
  limit?: number;
} = {}): Promise<{ items: DiagnosticsErrorItem[]; stats: DiagnosticsErrorStats }> {
  const query = new URLSearchParams();
  if (params.requestId) query.set("request_id", params.requestId);
  if (params.level) query.set("level", params.level);
  if (params.route) query.set("route", params.route);
  if (params.sinceMinutes) query.set("since_minutes", String(params.sinceMinutes));
  query.set("limit", String(params.limit ?? 50));
  return getJSON(`/errors?${query.toString()}`);
}

export async function clearDiagnosticsErrors(): Promise<{ cleared: number }> {
  const res = await authFetch(`${API_BASE}/diagnostics/errors`, { method: "DELETE" });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export function fetchRebuilds(status?: "pending" | "failed"): Promise<{
  items: RebuildItem[];
  stats: { pending: number; failed: number; max_attempts: number };
}> {
  return getJSON(`/rebuilds${status ? `?status=${status}` : ""}`);
}

export async function runMaintenance(vacuum = false): Promise<Record<string, any>> {
  const res = await authFetch(
    `${API_BASE}/diagnostics/maintenance?vacuum=${vacuum}`,
    { method: "POST" },
  );
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function optimizeVectorStore(): Promise<Record<string, any>> {
  const res = await authFetch(
    `${API_BASE}/diagnostics/vector-store/optimize`, { method: "POST" },
  );
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function rebuildSharedSeed(
  topic: string | null = null,
): Promise<{ status: string; topics: string[] }> {
  const res = await authFetch(`${API_BASE}/diagnostics/rebuild-shared-seed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function fetchVersion(): Promise<{
  name: string; version: string; git_sha: string; app_env: string;
}> {
  // /version sits outside /api and needs no auth — it is the first thing you check
  // when a deploy looks wrong, and it still answers when the owner-only summary
  // does not. Both nginx and the vite dev server need an explicit rule for it;
  // without one the SPA fallback returns index.html with HTTP 200, so guard on
  // the content type rather than letting res.json() throw a bare SyntaxError.
  const res = await fetch("/version", { headers: { Accept: "application/json" } });
  if (!res.ok) throw await readApiError(res);
  if (!(res.headers.get("content-type") || "").includes("application/json")) {
    throw new Error("/version 未被反向代理转发到后端（返回的不是 JSON）");
  }
  return res.json();
}

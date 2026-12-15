import { API_BASE, authFetch, readApiError } from "./client";

export async function getMe(): Promise<any> {
  const res = await authFetch(`${API_BASE}/auth/me`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function updateProfile(data: any): Promise<any> {
  const res = await authFetch(`${API_BASE}/auth/profile`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function changePassword(
  data: { current_password: string; new_password: string },
): Promise<{ ok: boolean; token: string }> {
  const res = await authFetch(`${API_BASE}/auth/password`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Multi-Channel APIs ──

export async function getChannels(): Promise<any> {
  const res = await authFetch(`${API_BASE}/settings/ai/channels`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function saveChannelSection(section: string, channels: any[]): Promise<any> {
  const res = await authFetch(`${API_BASE}/settings/ai/channels/${section}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(channels),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}
export async function testChannel(section: string, channel: any): Promise<any> {
  const res = await authFetch(`${API_BASE}/settings/ai/channels/test`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ section, channel }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export interface ReasoningProbeResult {
  status: "supported" | "unsupported" | "unknown" | "failed";
  values: string[];
  requests: number;
  detail: string;
}

export interface ProbeReasoningPayload {
  section?: "llm";
  channel_id?: string;
  api_base: string;
  api_key: string;
  keys?: string[];
  api_model: string;
  proxy?: string;
}

export async function probeChannelReasoning(
  payload: ProbeReasoningPayload,
): Promise<ReasoningProbeResult> {
  const res = await authFetch(`${API_BASE}/settings/ai/channels/probe-reasoning`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ section: "llm", ...payload }),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getChannelsHealth(): Promise<any> {
  const res = await authFetch(`${API_BASE}/settings/ai/channels/health`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Runtime tuning (retrieval) ──

export interface RetrievalTuningConfig {
  preset?: string;
  per_query_top_k?: number;
  sparse_top_k?: number;
  final_top_n?: number;
  embed_concurrency?: number;
  dedup_threshold?: number;
  end_to_end_timeout?: number;
  per_query_timeout?: number;
  reranker_read_timeout?: number;
  [key: string]: number | string | undefined;
}

export async function getTuning(): Promise<{
  values?: { retrieval?: RetrievalTuningConfig };
  presets?: Record<string, Record<string, number>>;
  [key: string]: any;
}> {
  const res = await authFetch(`${API_BASE}/settings/tuning`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function saveTuning(config: { retrieval: RetrievalTuningConfig } | Record<string, any>): Promise<any> {
  const res = await authFetch(`${API_BASE}/settings/tuning`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(config),
  });
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

// ── Admin (owner only) ──

export async function getAuditLogs(params: { event?: string; limit?: number; offset?: number } = {}): Promise<any> {
  const qs = new URLSearchParams();
  if (params.event) qs.set("event", params.event);
  if (params.limit) qs.set("limit", String(params.limit));
  if (params.offset) qs.set("offset", String(params.offset));
  const res = await authFetch(`${API_BASE}/admin/audit?${qs}`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

export async function getAdminUsers(): Promise<any> {
  const res = await authFetch(`${API_BASE}/admin/users`);
  if (!res.ok) throw await readApiError(res);
  return res.json();
}

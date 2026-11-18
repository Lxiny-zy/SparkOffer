import { API_BASE, authFetch, readApiError } from "./client";
import type { GenerationResult, GenerationSnapshot } from "../types/generation";

export interface TrainingRun {
  run_id: string;
  kind: "interview" | "workspace" | "job_prep";
  status: "queued" | "running" | "succeeded" | "failed" | "interrupted" | "deleted";
  session_id: string | null;
  result: GenerationResult | null;
  error: string | null;
  created_at: string;
  attempt?: number;
  reviewed?: boolean;
}

export interface TrainingReplay {
  run: TrainingRun;
  cursor: number;
  attempt: number;
  reset: boolean;
  snapshot: GenerationSnapshot;
  events: { type: string; event_seq: number }[];
}

export async function getTrainingReplay(runId: string, signal?: AbortSignal): Promise<TrainingReplay> {
  const response = await authFetch(`${API_BASE}/training-runs/${encodeURIComponent(runId)}/replay`, { signal });
  if (!response.ok) throw await readApiError(response);
  return response.json();
}

export async function getTrainingRuns(signal?: AbortSignal): Promise<TrainingRun[]> {
  const response = await authFetch(`${API_BASE}/training-runs`, { signal });
  if (!response.ok) throw await readApiError(response);
  return (await response.json()).items || [];
}

export async function retryTrainingRun(runId: string): Promise<TrainingRun> {
  const response = await authFetch(`${API_BASE}/training-runs/${encodeURIComponent(runId)}/retry`, { method: "POST" });
  if (!response.ok) throw await readApiError(response);
  return response.json();
}

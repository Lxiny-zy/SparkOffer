import { API_BASE, authFetch, readApiError } from "./client";
import { fetchSSE, type SSECallbacks } from "./sse";
import type { Profile, TopicInfo } from "../types/api";
import type { GenerationResult } from "../types/generation";

export interface JobPreview {
  role_summary?: string;
  focus_areas?: { area: string; priority?: string; reason?: string }[];
  prep_priorities?: string[];
  resume_alignment?: {
    resume_used?: boolean;
    fit_assessment?: string;
    matching_evidence?: string[];
    risk_gaps?: string[];
    recommended_stories?: { project: string; reason: string }[];
  };
  likely_question_groups?: { title: string; reason: string; sample_questions: string[] }[];
  [key: string]: unknown;
}

export interface TargetInput {
  company: string;
  position: string;
  jd_text: string;
  interview_date: string | null;
  daily_minutes: number;
  use_resume: boolean;
  preview: JobPreview | null;
  version?: number;
}

export interface JobTarget extends TargetInput {
  id: string;
  version: number;
  status: "active" | "archived";
  is_current: number;
  updated_at: string;
  recent_sessions?: WorkspaceSession[];
}

export interface TargetSummary extends Omit<JobTarget, "jd_text" | "preview"> {
  sessions: number;
  completed: number;
}

export interface TrainingTask {
  id: string;
  title: string;
  reason: string;
  kind: "topic_drill" | "jd_prep";
  topic: string | null;
  estimated_minutes: number;
  question_count?: number;
  training_format?: "quick" | "standard" | "deep";
  target_version: number | null;
  status: "planned" | "generating" | "in_progress" | "completed" | "skipped";
  session_id: string | null;
  avg_score: number | null;
}

export interface TrainingPlan {
  id: string;
  day: string;
  minutes: number;
  tasks: TrainingTask[];
}

export interface WorkspaceSession {
  session_id: string;
  mode: string;
  topic: string | null;
  position: string | null;
  company: string | null;
  status: "completed" | "in_progress";
  avg_score: number | null;
  answered: number;
  total: number;
  updated_at: string;
  job_target_version?: number;
}

export interface WorkspaceData {
  targets: TargetSummary[];
  target: JobTarget | null;
  plan: TrainingPlan | null;
  topics: Record<string, TopicInfo>;
  profile: Profile;
  recent_sessions: WorkspaceSession[];
}

async function request<T>(path: string, method = "GET", body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await authFetch(`${API_BASE}${path}`, {
    method, signal,
    ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  });
  if (!response.ok) throw await readApiError(response);
  return response.json();
}

export const getWorkspace = (day: string, signal?: AbortSignal) => request<WorkspaceData>(`/workspace?day=${encodeURIComponent(day)}`, "GET", undefined, signal);
export const getTargets = (signal?: AbortSignal) => request<{ items: TargetSummary[] }>("/job-targets", "GET", undefined, signal);
export const getTarget = (id: string, signal?: AbortSignal) => request<JobTarget>(`/job-targets/${encodeURIComponent(id)}`, "GET", undefined, signal);
export const saveTarget = (body: TargetInput, id?: string) => request<JobTarget>(id ? `/job-targets/${encodeURIComponent(id)}` : "/job-targets", id ? "PUT" : "POST", body);
export const setCurrentTarget = (target_id: string | null) => request("/job-targets/current", "PUT", { target_id });
export const archiveTarget = (id: string, archived: boolean) => request<JobTarget>(`/job-targets/${encodeURIComponent(id)}/archive`, "PATCH", { archived });
export const createPlan = (day: string, minutes: number, target: JobTarget | null) => request<TrainingPlan>("/workspace/plan", "POST", { day, minutes, target_id: target?.id ?? null, target_version: target?.version ?? null });
export const updateTask = (id: string, status: "planned" | "skipped") => request<TrainingTask>(`/workspace/tasks/${encodeURIComponent(id)}`, "PATCH", { status });
export const startTask = (id: string, callbacks?: SSECallbacks, signal?: AbortSignal) => fetchSSE<GenerationResult>(`${API_BASE}/workspace/tasks/${encodeURIComponent(id)}/start`, { method: "POST" }, callbacks, signal);

export function localDay() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

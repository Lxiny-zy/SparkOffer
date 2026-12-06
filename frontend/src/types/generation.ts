import type { Question } from "./api";

export type QuestionQualityReason =
  | "question_count_mismatch"
  | "validation_timeout"
  | "validation_incomplete"
  | "cold_start"
  | (string & {});

export interface QuestionQuality {
  status: "passed" | "degraded" | "not_applicable";
  reason?: QuestionQualityReason;
  bad_ids?: (number | string)[];
  checks?: string[];
  requested?: number;
  actual?: number;
}

export type SparseRetrievalStatus = "applied" | "off" | "degraded" | "empty";

export interface RAGChunkDetail {
  score: number;
  source: string;
  dense_score?: number | null;
  sparse_score?: number | null;
}

export interface RAGRetrievalMetrics {
  relevance: number;
  coverage: number;
  diversity: number;
  chunk_details: RAGChunkDetail[];
  from_cache?: boolean;
  dense_chunks?: number;
  sparse_chunks?: number;
  sparse_only_chunks?: number;
  sparse_status?: SparseRetrievalStatus;
  sparse_failures?: string[];
  dense_unavailable?: boolean;
  dense_index_not_ready?: boolean;
  failed_queries?: number;
  detail?: Record<string, unknown>;
}

export interface PipelineStageEvent {
  type?: "pipeline_stage";
  stage: string;
  label?: string;
  status: "start" | "ok" | "error";
  ts: number;
  duration_ms?: number;
  detail?: string;
  rag_metrics?: RAGRetrievalMetrics;
  dense_chunks?: number;
  sparse_chunks?: number;
  sparse_only_chunks?: number;
  sparse_status?: SparseRetrievalStatus;
  sparse_failures?: string[];
  dense_unavailable?: boolean;
  dense_index_not_ready?: boolean;
  index_not_ready?: boolean;
  retrieval?: {
    dense_chunks?: number;
    sparse_chunks?: number;
    sparse_only_chunks?: number;
    sparse_status?: SparseRetrievalStatus;
    sparse_failures?: string[];
    dense_unavailable?: boolean;
    dense_index_not_ready?: boolean;
    failed_queries?: number;
  };
}

export interface GenerationCallbacks {
  onRun?: (runId: string) => void;
  onSnapshot?: (snapshot: GenerationSnapshot) => void;
  onQuestion?: (question: Question) => void;
  onQuestionUpdate?: (question: Question) => void;
  onStage?: (event: PipelineStageEvent) => void;
  onQuality?: (quality: QuestionQuality) => void;
}

export interface GenerationSnapshot {
  questions?: Question[];
  stages?: Record<string, PipelineStageEvent>;
  quality?: QuestionQuality;
}

export interface GenerationResult {
  session_id: string;
  mode?: string;
  topic?: string;
  status?: string;
  total?: number;
  quality?: QuestionQuality;
  questions?: Question[];
  artifact_digest?: string;
  artifact_schema?: string;
}

/** Share event dispatch across the workbench and free-training entry points. */
export function dispatchGenerationEvent(event: { type: string; data?: any; [key: string]: any }, callbacks?: GenerationCallbacks) {
  switch (event.type) {
    case "run": callbacks?.onRun?.(event.run_id); break;
    case "snapshot": callbacks?.onSnapshot?.(event.data); break;
    case "question": callbacks?.onQuestion?.(event.data); break;
    case "question_update": callbacks?.onQuestionUpdate?.(event.data); break;
    case "pipeline_stage": callbacks?.onStage?.(event as PipelineStageEvent); break;
    case "quality": callbacks?.onQuality?.(event.data); break;
  }
}

/** Repairs replace the same ID even when gateways serialize numeric IDs as strings. */
export function mergeQuestion(questions: Question[], incoming: Question): Question[] {
  const index = questions.findIndex(question => String(question.id) === String(incoming.id));
  if (index < 0) return [...questions, incoming];
  return questions.map((question, position) => position === index ? { ...question, ...incoming } : question);
}

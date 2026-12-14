import type { QuestionQuality } from "./generation";

export interface Question {
  // Usually a number, but the LLM can emit string ids like "Q2" — never
  // Number() them (see Interview.tsx restore path).
  id: number | string;
  question: string;
  difficulty?: number;
  focus_area?: string;
  category?: string;
  intent?: string;
}

export interface Score {
  question_id: number;
  score: number;
  assessment?: string;
  improvement?: string;
  understanding?: string;
  weak_point?: string | null;
  key_missing?: string[];
  difficulty?: number;
}

export interface Overall {
  avg_score?: number;
  summary?: string;
  new_weak_points?: WeakPoint[];
  new_strong_points?: StrongPoint[];
  communication_observations?: CommunicationObservations;
  thinking_patterns?: ThinkingPatterns;
  topic_mastery?: { notes?: string; score?: number };
  dimension_scores?: Record<string, number>;
  role_fit_summary?: string;
}

export interface WeakPoint {
  id?: string;
  point: string;
  topic?: string;
  times_seen?: number;
  improved?: boolean;
  review_status?: "accepted" | "disputed";
  user_note?: string;
  sr?: { next_review?: string };
  evidence?: { source: string; session_id?: string | null; observed_at: string; point?: string; rule_version?: string; match_method?: string;
    questions?: { question_id: string | number; score: number; difficulty?: number; assessment?: string; weak_point?: string }[] }[];
}

export interface StrongPoint {
  point: string;
  topic?: string;
}

export interface ThinkingPatterns {
  strengths?: string[];
  gaps?: string[];
}

export interface CommunicationObservations {
  style?: string;
  habits?: string[];
  suggestions?: string[];
  style_update?: string;
  new_habits?: string[];
  new_suggestions?: string[];
}

export interface ScoreHistoryEntry {
  date: string;
  avg_score: number;
  mode: string;
  topic?: string;
  dimension_scores?: Record<string, number>;
}

export interface TopicMastery {
  score?: number;
  level?: number;
  notes?: string;
  retrospective?: string;
  retrospective_at?: string;
  last_assessed?: string;
}

export interface TopicMemoryEvidence {
  session_id: string;
  question_id: number | string;
  quote: string;
  score?: number | null;
}

export interface TopicMemoryItem {
  id: string;
  category: "recurring_gap" | "effective_strategy" | "progress_pattern";
  claim: string;
  evidence: TopicMemoryEvidence[];
  review_status?: "candidate" | "accepted" | "disputed";
  user_note?: string;
  user_reviews?: { status: "accepted" | "disputed"; note: string; at: string }[];
}

export interface TopicMemory {
  schema?: string;
  source_sessions?: string[];
  updated_at?: string;
  items?: TopicMemoryItem[];
  reviews?: Record<string, {
    status: "accepted" | "disputed";
    note?: string;
    anchor?: Pick<TopicMemoryItem, "claim" | "category" | "evidence">;
  }>;
}

export interface Profile {
  stats?: {
    total_sessions: number;
    total_answers?: number;
    resume_sessions?: number;
    drill_sessions?: number;
    job_prep_sessions?: number;
    avg_score?: number | string;
    resume_avg_score?: number | string | null;
    drill_avg_score?: number | string | null;
    job_prep_avg_score?: number | string | null;
    score_history?: ScoreHistoryEntry[];
  };
  topic_mastery?: Record<string, TopicMastery>;
  previous_topic_mastery?: Record<string, TopicMastery>;
  weak_points?: WeakPoint[];
  strong_points?: StrongPoint[];
  thinking_patterns?: ThinkingPatterns;
  communication?: CommunicationObservations;
  topic_memories?: Record<string, TopicMemory>;
  /** key→display-name for topics (mastery/weak/strong store topic *keys*). */
  topic_names?: Record<string, string>;
  updated_at?: string;
}

export interface Session {
  session_id: string;
  mode: string;
  topic?: string;
  created_at: string;
  questions?: Question[];
  scores?: Score[];
  review?: string;
  overall?: Overall;
  answers?: { question_id: number; answer: string }[];
}

export interface TopicInfo {
  name: string;
  icon?: string;
  dir?: string;
  enabled?: boolean;
}

export interface AlgorithmCard {
  id: string;
  title: string;
  problem_text: string;
  difficulty: string;
  language: string;
  tags: string[];
  solution: string;
  conversation_history?: { role: string; content: string }[];
  source_url?: string;
  note?: string;
  created_at: string;
}

export interface Favorite {
  id: string;
  session_id?: string;
  question: string;
  user_answer?: string;
  reference_answer?: string;
  score?: number | null;
  assessment?: string;
  topic?: string;
  difficulty?: string;
  tags: string[];
  created_at: string;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface DueReview {
  point: string;
  topic?: string;
}

export interface HardRequirement {
  requirement: string;
  status: "met" | "unmet" | "unconfirmed" | string;
  evidence?: string;
}

export interface ResumeAlignment {
  resume_used?: boolean;
  fit_assessment?: string;
  matching_evidence?: string[];
  risk_gaps?: string[];
  expression_gaps?: string[];
  evidence_gaps?: string[];
  capability_gaps?: string[];
  hard_requirements?: HardRequirement[];
  recommended_stories?: { project: string; reason: string }[];
}

export interface JobPreview {
  company?: string;
  position?: string;
  role_summary?: string;
  focus_areas?: { area: string; priority?: string; reason?: string }[];
  prep_priorities?: string[];
  resume_alignment?: ResumeAlignment;
  likely_question_groups?: { title: string; reason: string; sample_questions: string[] }[];
  question_blueprint?: Record<string, unknown>[];
  [key: string]: unknown;
}

export interface InterviewStartResponse {
  session_id: string;
  mode: string;
  topic?: string;
  questions?: Question[];
  quality?: QuestionQuality;
  message?: string;
  preview?: JobPreview;
  company?: string;
  position?: string;
  meta?: Record<string, any>;
}

export interface EndInterviewResponse {
  session_id: string;
  mode: string;
  review: string;
  scores?: Score[];
  overall?: Overall;
  meta?: Record<string, any>;
  dimension_scores?: Record<string, number>;
  avg_score?: number;
}

export interface User {
  id: string;
  username: string;
  name?: string;
  email?: string;
  is_owner?: boolean;
}

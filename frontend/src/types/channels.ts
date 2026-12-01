export type ReasoningEffort = string;

export interface LLMChannel {
  capabilities?: ("text" | "tools" | "vision" | "json_schema")[] | null;
  id: string;
  name: string;
  api_base: string;
  keys: string[];
  model: string;
  temperature: number | null;
  reasoning_effort?: ReasoningEffort;
  max_output_tokens: number;
  provider_max_tokens?: number | null;
  context_window: number;
  priority: number;
  enabled: boolean;
  proxy?: string;
}

export interface EmbeddingChannel {
  id: string;
  name: string;
  backend: "api" | "local";
  api_base: string;
  keys: string[];
  api_model: string;
  vector_space?: string;
  expected_dimensions?: number | null;
  local_model: string;
  local_path: string;
  priority: number;
  enabled: boolean;
  proxy?: string;
}

export interface RerankerChannel {
  id: string;
  name: string;
  api_base: string;
  keys: string[];
  api_model: string;
  priority: number;
  enabled: boolean;
  proxy?: string;
}

export interface ChannelHealth {
  id: string;
  name: string;
  healthy: boolean;
  available?: boolean;
  probing?: boolean;
  error_count: number;
  cooldown_until: number | null;
  current_key_index: number;
}

export interface SectionChannels<T> {
  channels: T[];
  health: ChannelHealth[];
}

export interface AllChannelsResponse {
  llm: SectionChannels<LLMChannel>;
  embedding: SectionChannels<EmbeddingChannel>;
  reranker: SectionChannels<RerankerChannel>;
}

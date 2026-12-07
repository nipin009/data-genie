export type ChartType = "bar" | "line" | "pie" | "table" | "none";

export interface ChartSpec {
  type: ChartType;
  x?: string | null;
  y?: string | null;
  reason?: string | null;
}

export interface SchemaTable {
  columns: string[];
  primary_keys: string[];
  foreign_keys: Array<{ constrained_columns?: string[]; referred_table?: string; referred_columns?: string[] }>;
  row_count?: number | null;
}

export interface SchemaPayload {
  tables: Record<string, SchemaTable>;
  join_edges: Array<{ from_table: string; from_col: string; to_table: string; to_col: string }>;
}

export interface ChatMessage {
  id: string;
  model?: string | null;
  role: "user" | "assistant";
  content: string;
  classification?: string;
  sql?: string | null;
  columns?: string[];
  rows?: Record<string, unknown>[];
  rowCount?: number;
  truncated?: boolean;
  chart?: ChartSpec;
  clarificationQuestions?: string[];
  selectedTables?: string[];
  validationError?: string | null;
  feedbackMessageId?: string | null;
  feedbackRating?: "up" | "down";
  view?: "chart" | "table";
}

export interface ChatResponsePayload {
  conversation_id: string;
  classification: string;
  answer: string;
  sql?: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  truncated: boolean;
  chart: ChartSpec;
  clarification_questions: string[];
  selected_tables: string[];
  validation_error?: string | null;
  error_code?: string | null;
  warnings?: string[];
  cached?: boolean;
  request_id?: string | null;
  model?: string | null;
  assistant_message_id?: string | null;
}

export interface HistoryMessagePayload {
  message_id?: string | null;
  role: "user" | "assistant";
  content: string;
  metadata?: Partial<ChatResponsePayload> | null;
}

export interface DashboardSession {
  conversation_id: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface DashboardLog {
  log_id: string;
  conversation_id?: string | null;
  request_text: string;
  classification?: string | null;
  row_count?: number | null;
  latency_ms?: number | null;
  status: string;
  error_text?: string | null;
  created_at: string;
}

export interface DashboardMetrics {
  window_requests: number;
  window_size: number;
  successful_requests: number;
  failed_requests: number;
  failure_rate: number;
  avg_latency_ms: number | null;
  p95_latency_ms: number | null;
  classification_counts: Record<string, number>;
  positive_feedback: number;
  negative_feedback: number;
  feedback_score: number | null;
  p50_latency_ms?: number | null;
  blocked_by_code?: Record<string, number>;
  block_rate?: number;
  guardrail_events?: Record<string, number>;
  repair_success_rate?: number | null;
  cache_hit_rate?: number;
  avg_llm_calls?: number | null;
  node_latency_ms?: Record<string, { p50: number | null; p95: number | null }>;
}

export type ModelProvider = "ollama" | "gemini";

export interface ModelOption {
  id: ModelProvider;
  label: string;
  model: string;
  available: boolean;
  reason: string;
  default: boolean;
}

export interface DomainPayload {
  name: string;
  subject: string;
  summary: string;
  example_questions: string[];
  tables: number;
  as_of: string | null;
}

export interface ModelsPayload {
  default: ModelProvider | "none";
  switchable: boolean;
  models: ModelOption[];
}

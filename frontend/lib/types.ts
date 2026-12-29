export type ChartType = "bar" | "line" | "area" | "pie" | "kpi" | "table" | "none";

export interface ChartSpec {
  type: ChartType;
  x?: string | null;
  y?: string | null;
  ys?: string[];
  series?: string | null;
  reason?: string | null;
}

export interface SchemaTable {
  columns: string[];
  primary_keys: string[];
  foreign_keys: Array<{ constrained_columns?: string[]; referred_table?: string; referred_columns?: string[] }>;
  row_count?: number | null;
  /** Made by someone on the Data page, not part of the main dataset. */
  created?: boolean;
}

export type ColumnType = "text" | "integer" | "decimal" | "date" | "boolean";

/** A table made on the Data page. Every one has an automatic `id` key. */
export interface UserTable {
  name: string;
  description: string;
  row_count: number;
  columns: Array<{ name: string; type: ColumnType }>;
  updated_at: string;
  can_edit: boolean;
  hidden_in_chat: string[];
}

export interface DataRefresh {
  live: boolean;
  last_synced_at: string | null;
  refresh_hours: number | null;
  running: boolean;
  error: string | null;
}

export interface SchemaPayload {
  tables: Record<string, SchemaTable>;
  join_edges: Array<{ from_table: string; from_col: string; to_table: string; to_col: string }>;
}

export type Row = Record<string, unknown>;

export interface Step {
  node: string;
  label: string;
  ms?: number | null;
  ok?: boolean;
}

export type MessageStatus = "streaming" | "done" | "error" | "stopped";

/** Where the SQL that answered came from. */
export type AnswerSource = "verified" | "compiled" | "generated" | "cached";

export interface Consensus {
  candidates: number;
  agree: boolean | null;
  chosen: AnswerSource;
  /** Present when candidates disagreed: how the other one read the question. */
  alternative?: { source: AnswerSource; reading: string; row_count: number; sql?: string } | null;
}

export interface ResultCheck {
  code: string;
  message: string;
}

export interface Confidence {
  level: "high" | "medium" | "low";
  reasons: string[];
}

/** A change to the user's own table, proposed in the chat. "pending" waits for their approval. */
export interface TableChange {
  status: "need_info" | "pending" | "applying" | "applied" | "rejected" | "failed" | "replaced";
  button?: string;
  danger?: boolean;
  result?: string;
  /** This message is itself the typed decision, so its text already says what happened. */
  reply?: boolean;
  /** An earlier proposal that this answer decided or replaced. */
  resolves?: { message_id: string; status: TableChange["status"]; result?: string };
}

/** One thing the answering loop did before it answered. */
export interface Investigation {
  kind: "look_up" | "query";
  note: string;
  words?: string[];
  sql?: string;
  ok?: boolean;
  rows?: number | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  status?: MessageStatus;
  question?: string;
  model?: string | null;
  classification?: string;
  interpretation?: string;
  sql?: string | null;
  sqlRepaired?: boolean;
  cached?: boolean;
  columns?: string[];
  rows?: Row[];
  rowCount?: number;
  truncated?: boolean;
  chart?: ChartSpec;
  clarificationQuestions?: string[];
  selectedTables?: string[];
  validationError?: string | null;
  errorCode?: string | null;
  feedbackMessageId?: string | null;
  feedbackRating?: "up" | "down";
  steps?: Step[];
  stage?: string | null;
  waitSeconds?: number | null;
  llmCalls?: number;
  followUps?: string[];
  requestId?: string | null;
  elapsedMs?: number;
  warnings?: string[];
  answerSource?: AnswerSource | null;
  verifiedExample?: string | null;
  consensus?: Consensus | null;
  checks?: ResultCheck[];
  assumptions?: string[];
  confidence?: Confidence | null;
  tableChange?: TableChange | null;
  investigation?: Investigation[];
  /** What the loop is doing right now, while the answer streams. */
  thoughts?: string[];
}

export interface ChatResponsePayload {
  conversation_id: string;
  classification: string;
  answer: string;
  sql?: string | null;
  columns: string[];
  rows: Row[];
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
  interpretation?: string;
  steps?: Step[];
  llm_calls?: number;
  repaired?: boolean;
  follow_ups?: string[];
  answer_source?: AnswerSource | null;
  verified_example?: string | null;
  consensus?: Consensus | null;
  checks?: ResultCheck[];
  assumptions?: string[];
  confidence?: Confidence | null;
  table_change?: TableChange | null;
  investigation?: Investigation[];
}

export interface HistoryMessagePayload {
  message_id?: string | null;
  role: "user" | "assistant";
  content: string;
  metadata?: (Partial<ChatResponsePayload> & { repair_count?: number; trace?: { llm_calls?: number } }) | null;
}

export interface Conversation {
  conversation_id: string;
  title: string;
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
  p50_latency_ms?: number | null;
  p95_latency_ms: number | null;
  classification_counts: Record<string, number>;
  positive_feedback: number;
  negative_feedback: number;
  feedback_score: number | null;
  blocked_by_code?: Record<string, number>;
  block_rate?: number;
  guardrail_events?: Record<string, number>;
  repair_success_rate?: number | null;
  cache_hit_rate?: number;
  avg_llm_calls?: number | null;
  node_latency_ms?: Record<string, { p50: number | null; p95: number | null }>;
}

export interface AnalyticsPoint {
  bucket: string;
  requests: number;
  failures: number;
  blocked: number;
  failure_rate: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
}

export interface ModelStats {
  model: string;
  requests: number;
  failures: number;
  blocked: number;
  failure_rate: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  avg_llm_calls: number | null;
  feedback_up: number;
  feedback_down: number;
  feedback_score: number | null;
}

export interface AnalyticsPayload {
  bucket: "day" | "hour";
  window_requests: number;
  timeseries: AnalyticsPoint[];
  by_model: ModelStats[];
  top_tables: Array<{ table: string; count: number }>;
}

export interface FreshnessEntry {
  table: string;
  column?: string | null;
  latest_value?: string | null;
  status: "ok" | "empty" | "no_temporal_column" | "unavailable" | string;
}

export interface KillSwitchState {
  enabled: boolean;
  reason?: string;
  [key: string]: unknown;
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

export interface ModelsPayload {
  default: ModelProvider | "none";
  switchable: boolean;
  models: ModelOption[];
}

export interface DomainPayload {
  name: string;
  subject: string;
  summary: string;
  example_questions: string[];
  tables: number;
  as_of: string | null;
  live?: boolean;
}

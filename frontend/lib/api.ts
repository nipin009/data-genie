import type {
  AnalyticsPayload, ChatResponsePayload, Conversation, DashboardLog, DashboardMetrics, DomainPayload,
  ColumnType, DataRefresh, TableChange, UserTable,
  FreshnessEntry, HistoryMessagePayload, KillSwitchState, ModelProvider, ModelsPayload, Row, SchemaPayload, ChartSpec, Step,
} from "./types";

// Same-origin: requests go to this app's /api/* proxy (app/api/[...path]/route.ts),
// which forwards them to the API with the user's identity. No key is ever in the bundle.
const JSON_HEADERS = { "Content-Type": "application/json" };

async function failure(res: Response, what: string): Promise<Error> {
  let detail = "";
  try {
    const body = await res.json();
    detail = typeof body?.detail === "string" ? body.detail : JSON.stringify(body?.detail ?? body);
  } catch {
    detail = await res.text().catch(() => "");
  }
  return new Error(`${what} (${res.status})${detail ? `: ${detail}` : ""}`);
}

async function getJson<T>(path: string, what: string): Promise<T> {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw await failure(res, what);
  return res.json();
}

async function sendJson<T>(method: string, path: string, body: unknown, what: string): Promise<T> {
  const res = await fetch(path, { method, headers: JSON_HEADERS, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!res.ok) throw await failure(res, what);
  return res.json();
}

export const getDomain = () => getJson<DomainPayload>("/api/domain", "Could not load dataset info");
export const getModels = () => getJson<ModelsPayload>("/api/models", "Could not load models");
export const getSchema = () => getJson<SchemaPayload>("/api/schema", "Could not load schema");
export const getHistory = async (cid: string) =>
  (await getJson<{ messages: HistoryMessagePayload[] }>(`/api/history/${encodeURIComponent(cid)}`, "Could not load the conversation")).messages || [];
export const listConversations = async () =>
  (await getJson<{ conversations: Conversation[] }>("/api/conversations", "Could not load conversations")).conversations || [];
export const renameConversation = (cid: string, title: string) =>
  sendJson("PATCH", `/api/conversations/${encodeURIComponent(cid)}`, { title }, "Could not rename");
export const deleteConversation = (cid: string) =>
  sendJson("DELETE", `/api/conversations/${encodeURIComponent(cid)}`, undefined, "Could not delete");
/** The user's decision on a table change proposed in the chat. */
export const decideTableChange = (messageId: string, decision: "approve" | "reject") =>
  sendJson<{ status: TableChange["status"]; result: string }>("POST", `/api/table-changes/${encodeURIComponent(messageId)}`,
    { decision }, "Could not do that");
export const postFeedback = (messageId: string, rating: "up" | "down", comment?: string) =>
  sendJson("POST", "/api/feedback", { message_id: messageId, rating, comment }, "Feedback failed");
/** Admin only: the answer's question and SQL join the verified examples (the server checks them first). */
export const addVerifiedExample = (messageId: string, question?: string) =>
  sendJson<{ status: string; example: { question: string } }>("POST", "/api/admin/verified-examples",
    { message_id: messageId, question }, "Not saved");
export const explainSql = (sql: string, question: string, model?: ModelProvider) =>
  sendJson<{ explanation: string }>("POST", "/api/explain-sql", { sql, question, model }, "Could not explain the query");

export const getMetrics = () => getJson<DashboardMetrics>("/api/dashboard/metrics", "Could not load metrics");
export const getAnalytics = (bucket: "day" | "hour") =>
  getJson<AnalyticsPayload>(`/api/dashboard/analytics?bucket=${bucket}`, "Could not load analytics");
export const getLogs = async () => (await getJson<{ logs: DashboardLog[] }>("/api/dashboard/logs?limit=200", "Could not load requests")).logs || [];
export const getFreshness = async () => (await getJson<{ tables: FreshnessEntry[] }>("/api/data-freshness", "Could not load data freshness")).tables || [];
export const getKillSwitch = () => getJson<KillSwitchState>("/api/admin/kill-switch", "Could not load the kill switch");
export const setKillSwitch = (enabled: boolean | null, reason: string) =>
  sendJson<KillSwitchState>("POST", "/api/admin/kill-switch", { enabled, reason }, "Could not change the kill switch");

export const getDataRefresh = () => getJson<DataRefresh>("/api/data-refresh", "Could not load the update status");
export const startDataRefresh = () =>
  sendJson<{ started: boolean }>("POST", "/api/admin/data-refresh", undefined, "Could not start the update");

// Tables people create on the Data page.
const tablePath = (name: string, rest = "") => `/api/tables/${encodeURIComponent(name)}${rest}`;
export const listUserTables = () => getJson<{ enabled: boolean; tables: UserTable[] }>("/api/tables", "Could not load your tables");
export const createUserTable = (body: {
  name: string; description?: string; columns?: Array<{ name: string; type: ColumnType }>; csv?: string;
}) => sendJson<UserTable>("POST", "/api/tables", body, "Table not created");
export const alterUserTable = (name: string, body: {
  action: "rename" | "describe" | "add_column" | "rename_column" | "drop_column";
  column?: string; new_name?: string; type?: ColumnType; description?: string;
}) => sendJson<UserTable>("PATCH", tablePath(name), body, "Table not changed");
export const dropUserTable = (name: string, confirm: string) =>
  sendJson("POST", tablePath(name, "/drop"), { confirm }, "Table not deleted");
export const truncateUserTable = (name: string, confirm: string) =>
  sendJson<{ removed: number }>("POST", tablePath(name, "/truncate"), { confirm }, "Table not emptied");
export const getUserRows = (name: string, q: { limit: number; offset: number; sort: string; desc: boolean }) =>
  getJson<{ rows: Row[]; total: number }>(
    tablePath(name, `/rows?limit=${q.limit}&offset=${q.offset}&sort=${encodeURIComponent(q.sort)}&desc=${q.desc}`), "Could not load the rows");
export const addUserRows = (name: string, body: { rows?: Row[]; csv?: string }) =>
  sendJson<{ added: number }>("POST", tablePath(name, "/rows"), body, "Rows not added");
export const updateUserRow = (name: string, id: number, values: Row) =>
  sendJson<{ row: Row }>("PATCH", tablePath(name, `/rows/${id}`), { values }, "Row not saved");
export const deleteUserRows = (name: string, ids: number[]) =>
  sendJson<{ deleted: number }>("POST", tablePath(name, "/rows/delete"), { ids }, "Rows not deleted");

export interface StreamHandlers {
  onStatus?: (stage: string) => void;
  onStep?: (step: Step) => void;
  onPlan?: (plan: { interpretation: string; tables: string[] }) => void;
  onSql?: (sql: { sql: string; tables: string[]; repaired: boolean; cached: boolean }) => void;
  onResult?: (result: { columns: string[]; rows: Row[]; row_count: number; truncated: boolean; chart: ChartSpec }) => void;
  onWait?: (wait: { reason: string; seconds: number }) => void;
  onThought?: (text: string) => void;
  onFinal: (payload: ChatResponsePayload) => void;
  onError: (message: string) => void;
}

/** Ask a question over server-sent events. Returns an abort function (Stop button). */
export function streamChat(message: string, conversationId: string | undefined, model: ModelProvider | undefined,
  handlers: StreamHandlers): () => void {
  const controller = new AbortController();
  let finished = false;
  (async () => {
    const res = await fetch("/api/chat/stream", {
      method: "POST", headers: JSON_HEADERS, signal: controller.signal,
      body: JSON.stringify({ message, conversation_id: conversationId, model }),
    });
    if (!res.ok || !res.body) throw await failure(res, "The question could not be sent");
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";
      for (const block of blocks) {
        const match = block.match(/event:\s*(\w+)\s*\ndata:\s*([\s\S]*)/);
        if (!match) continue;
        let data: any;
        try { data = JSON.parse(match[2]); } catch { continue; }
        switch (match[1]) {
          case "status": handlers.onStatus?.(data.stage); break;
          case "step": handlers.onStep?.(data); break;
          case "plan": handlers.onPlan?.(data); break;
          case "sql": handlers.onSql?.(data); break;
          case "result": handlers.onResult?.(data); break;
          case "wait": handlers.onWait?.(data); break;
          case "thought": handlers.onThought?.(data.text); break;
          case "final": finished = true; handlers.onFinal(data); break;
          case "error": finished = true; handlers.onError(data.message || "The workflow failed."); break;
        }
      }
    }
    if (!finished) handlers.onError("The connection closed before the answer arrived.");
  })().catch((e: unknown) => {
    if (controller.signal.aborted) return;
    handlers.onError(e instanceof Error ? e.message : String(e));
  });
  return () => controller.abort();
}

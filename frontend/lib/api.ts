import type { ChatResponsePayload, DashboardLog, DashboardMetrics, DashboardSession, HistoryMessagePayload, ModelProvider, ModelsPayload, SchemaPayload, DomainPayload } from "./types";

// Same-origin: requests go to this app's /api/* proxy (app/api/[...path]/route.ts),
// which forwards them to the API with the user's identity. No key is ever in the bundle.
const API_BASE = "";
const headers = (): Record<string, string> => ({ "Content-Type": "application/json" });
const authHeaders = (): Record<string, string> => ({});

export async function postChat(message: string, conversationId?: string, model?: ModelProvider): Promise<ChatResponsePayload> {
  const res = await fetch(`${API_BASE}/api/chat`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ message, conversation_id: conversationId, model }),
  });
  if (!res.ok) throw new Error(`Chat failed: ${res.status} ${await res.text()}`);
  return res.json();
}

export async function postClarify(conversationId: string, answers: string, model?: ModelProvider): Promise<ChatResponsePayload> {
  const res = await fetch(`${API_BASE}/api/clarify`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ conversation_id: conversationId, answers, model }),
  });
  if (!res.ok) throw new Error(`Clarify failed: ${res.status} ${await res.text()}`);
  return res.json();
}

export async function postFeedback(messageId: string, rating: "up" | "down", comment?: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/feedback`, {
    method: "POST", headers: headers(), body: JSON.stringify({ message_id: messageId, rating, comment }),
  });
  if (!res.ok) throw new Error(`Feedback failed: ${res.status} ${await res.text()}`);
}

export async function getDashboardSessions(): Promise<DashboardSession[]> {
  const res = await fetch(`${API_BASE}/api/dashboard/sessions`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load sessions: ${res.status}`);
  return (await res.json()).sessions || [];
}

export async function getDashboardLogs(): Promise<DashboardLog[]> {
  const res = await fetch(`${API_BASE}/api/dashboard/logs`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load logs: ${res.status}`);
  return (await res.json()).logs || [];
}

export async function getDashboardMetrics(): Promise<DashboardMetrics> {
  const res = await fetch(`${API_BASE}/api/dashboard/metrics`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load monitoring metrics: ${res.status}`);
  return res.json();
}

export async function getHistory(conversationId: string): Promise<HistoryMessagePayload[]> {
  const res = await fetch(`${API_BASE}/api/history/${encodeURIComponent(conversationId)}`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load chat history: ${res.status}`);
  return (await res.json()).messages || [];
}

export async function getDomain(): Promise<DomainPayload> {
  const res = await fetch(`${API_BASE}/api/domain`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load dataset info: ${res.status}`);
  return res.json();
}

export async function getModels(): Promise<ModelsPayload> {
  const res = await fetch(`${API_BASE}/api/models`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load models: ${res.status}`);
  return res.json();
}

export async function getSchema(): Promise<SchemaPayload> {
  const res = await fetch(`${API_BASE}/api/schema`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Could not load schema: ${res.status}`);
  return res.json();
}

/** SSE streaming variant: calls onStatus(stage) then onDone(payload). */
export function streamChat(
  message: string,
  conversationId: string | undefined,
  onStatus: (stage: string) => void,
  onDone: (payload: ChatResponsePayload) => void,
  onError: (msg: string) => void,
  model?: ModelProvider
) {
  fetch(`${API_BASE}/api/chat/stream`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ message, conversation_id: conversationId, model }),
  }).then(async (res) => {
    if (!res.ok || !res.body) throw new Error(`Stream failed: ${res.status} ${res.body ? await res.text() : ""}`.trim());
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop() || "";
      for (const part of parts) {
        const m = part.match(/event:\s*(\w+)\s*\ndata:\s*([\s\S]*)/);
        if (!m) continue;
        const [, evt, data] = m;
        try {
          const json = JSON.parse(data);
          if (evt === "status") onStatus(json.stage);
          else if (evt === "final") onDone(json as ChatResponsePayload);
          else if (evt === "error") onError(json.message || "stream error");
        } catch { /* ignore partial */ }
      }
    }
  }).catch((e) => onError(String(e)));
}

export function downloadCsv(columns: string[], rows: Record<string, unknown>[]) {
  const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const csv = [columns.join(","), ...rows.map((r) => columns.map((c) => esc(r[c])).join(","))].join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "results.csv";
  a.click();
  URL.revokeObjectURL(url);
}

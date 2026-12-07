"use client";
import { useEffect, useRef, useState } from "react";
import type { ChatMessage, ChatResponsePayload, DomainPayload, HistoryMessagePayload, ModelOption, ModelProvider } from "../lib/types";
import { getDomain, getHistory, getModels, postChat, postClarify, postFeedback, streamChat } from "../lib/api";
import ChatMessageView from "../components/ChatMessage";
import DashboardPanel from "../components/DashboardPanel";
import SchemaExplorer from "../components/SchemaExplorer";

// Example questions come from the semantic layer (GET /api/domain), so they
// always fit the connected dataset; these are used only if that call fails.
const FALLBACK_SUGGESTIONS = ["What tables are available?", "What can you tell me about this data?"];
const CONVERSATION_STORAGE_KEY = "data_genie_conversation_id";
const MODEL_STORAGE_KEY = "data_genie_model";

function toMsg(r: ChatResponsePayload): ChatMessage {
  return {
    id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, role: "assistant", content: r.answer,
    classification: r.classification, sql: r.sql, columns: r.columns, rows: r.rows,
    rowCount: r.row_count, truncated: r.truncated, chart: r.chart,
    clarificationQuestions: r.clarification_questions, selectedTables: r.selected_tables,
    validationError: r.validation_error ?? (r.error_code ? `Guardrail: ${r.error_code}` : null), view: "chart",
    feedbackMessageId: r.assistant_message_id, model: r.model,
  };
}

function historyToMsg(message: HistoryMessagePayload, index: number): ChatMessage {
  const metadata = message.metadata || {};
  if (message.role === "user") return { id: `history-user-${index}`, role: "user", content: message.content };
  return {
    id: `history-assistant-${index}`, role: "assistant", content: message.content,
    classification: metadata.classification, sql: metadata.sql, columns: metadata.columns,
    rows: metadata.rows, rowCount: metadata.row_count, truncated: metadata.truncated,
    chart: metadata.chart, clarificationQuestions: metadata.clarification_questions,
    selectedTables: metadata.selected_tables, validationError: metadata.validation_error ?? (metadata.error_code ? `Guardrail: ${metadata.error_code}` : null), view: "chart",
    feedbackMessageId: message.message_id,
  };
}

export default function ChatPage() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [convId, setConvId] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [stage, setStage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [useStream, setUseStream] = useState(true);
  const [dashboardOpen, setDashboardOpen] = useState(false);
  const [tablesOpen, setTablesOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const [clarification, setClarification] = useState<string[]>([]);
  const bottom = useRef<HTMLDivElement>(null);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [switchable, setSwitchable] = useState(false);
  const [model, setModel] = useState<ModelProvider | undefined>(undefined);
  const [domain, setDomain] = useState<DomainPayload | null>(null);

  useEffect(() => { getDomain().then(setDomain).catch(() => setDomain(null)); }, []);

  useEffect(() => {
    getModels().then((r) => {
      setModels(r.models); setSwitchable(r.switchable);
      const saved = localStorage.getItem(MODEL_STORAGE_KEY) as ModelProvider | null;
      const usable = (id?: string | null) => r.models.find((m) => m.id === id && m.available)?.id;
      setModel(usable(saved) ?? usable(r.default) ?? r.models.find((m) => m.available)?.id);
    }).catch(() => setModels([]));
  }, []);

  function chooseModel(id: ModelProvider) {
    setModel(id); localStorage.setItem(MODEL_STORAGE_KEY, id);
  }

  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth" }); }, [messages, stage]);

  async function loadConversation(conversationId: string) {
    setError(null); setLoading(true); setStage("restoring history");
    try {
      const history = await getHistory(conversationId);
      const restored = history.map(historyToMsg);
      setMessages(restored);
      const latest = restored[restored.length - 1];
      setClarification(latest?.classification === "ambiguous" ? (latest.clarificationQuestions || []) : []);
      setConvId(conversationId);
      localStorage.setItem(CONVERSATION_STORAGE_KEY, conversationId);
      setDashboardOpen(false);
    } catch (e: unknown) {
      localStorage.removeItem(CONVERSATION_STORAGE_KEY);
      setError(e instanceof Error ? e.message : String(e));
    } finally { setLoading(false); setStage(null); }
  }

  useEffect(() => {
    const saved = localStorage.getItem(CONVERSATION_STORAGE_KEY);
    if (saved) void loadConversation(saved);
  }, []);

  async function send(text?: string) {
    const content = (text ?? input).trim();
    if (!content || loading) return;
    setError(null); setLoading(true); setStage(useStream ? "connecting" : "thinking");
    const user: ChatMessage = { id: `u-${Date.now()}`, role: "user", content };
    setMessages((m) => [...m, user]);
    setInput("");
    try {
      if (clarification.length > 0) {
        const r = await postClarify(convId || "", content, model);
        setMessages((m) => [...m, toMsg(r)]);
        setClarification(r.classification === "ambiguous" ? r.clarification_questions : []);
        setLoading(false); setStage(null);
      } else if (useStream) {
        streamChat(content, convId,
          (s) => setStage(s),
          (payload) => {
            if (payload.conversation_id) { setConvId(payload.conversation_id); localStorage.setItem(CONVERSATION_STORAGE_KEY, payload.conversation_id); }
            setMessages((m) => [...m, toMsg(payload)]);
            setClarification(payload.classification === "ambiguous" ? payload.clarification_questions : []);
            setLoading(false); setStage(null);
          },
          (msg) => { setError(msg); setLoading(false); setStage(null); },
          model);
        // conv id unknown until final; store optimistic — server creates if absent
      } else {
        const r = await postChat(content, convId, model);
        setConvId(r.conversation_id); localStorage.setItem(CONVERSATION_STORAGE_KEY, r.conversation_id);
        setMessages((m) => [...m, toMsg(r)]);
        setClarification(r.classification === "ambiguous" ? r.clarification_questions : []);
        setLoading(false); setStage(null);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
      setLoading(false); setStage(null);
    }
  }

  async function submitFeedback(messageId: string, rating: "up" | "down") {
    try {
      await postFeedback(messageId, rating);
      setMessages((current) => current.map((message) => message.feedbackMessageId === messageId
        ? { ...message, feedbackRating: rating } : message));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <main className="mx-auto flex h-screen max-w-3xl flex-col px-4">
      <header className="flex items-center gap-3 border-b border-slate-800 py-4">
        <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-500 font-bold text-slate-950">DG</div>
        <div className="flex-1">
          <h1 className="text-lg font-bold leading-tight">Data Genie — Text-to-SQL</h1>
          <p className="text-xs text-slate-400">Your data assistant</p>
        </div>
        {switchable && models.length > 0 && (
          <select aria-label="Model" value={model ?? ""} disabled={loading}
            onChange={(e) => chooseModel(e.target.value as ModelProvider)}
            title={models.find((m) => m.id === model)?.label ?? "Choose a model"}
            className="rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-60">
            {models.map((m) => (
              <option key={m.id} value={m.id} disabled={!m.available} title={m.reason || m.model}>
                {m.label}{m.available ? "" : " (unavailable)"}
              </option>
            ))}
          </select>
        )}
        <label className="flex items-center gap-1 text-xs text-slate-400">
          <input type="checkbox" checked={useStream} onChange={(e) => setUseStream(e.target.checked)} /> stream
        </label>
        <button onClick={() => setTablesOpen((v) => !v)} className={`rounded-lg border px-2 py-1 text-xs hover:bg-slate-800 ${tablesOpen ? "border-sky-400 text-sky-200" : "border-slate-700 text-slate-300"}`}>Tables</button>
        <button onClick={() => setDashboardOpen(true)} className="rounded-lg border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800">Dashboard</button>
        <button onClick={() => { setMessages([]); setConvId(undefined); localStorage.removeItem(CONVERSATION_STORAGE_KEY); setError(null); }}
          className="rounded-lg border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-800">New chat</button>
      </header>

      {messages.length === 0 && (
        <div className="my-auto pb-16">
          <h2 className="text-center text-2xl font-semibold">What would you like to know?</h2>
          <p className="mt-2 text-center text-sm text-slate-400">
            {domain ? `Ask about ${domain.subject}: ${domain.tables} tables.` : "Ask a question about your connected business data."}
          </p>
          {domain?.summary && <p className="mt-1 text-center text-xs text-slate-500">{domain.summary}</p>}
          <div className="mt-3 flex flex-wrap justify-center gap-2">
            {(domain?.example_questions?.length ? domain.example_questions : FALLBACK_SUGGESTIONS).map((s) => (
              <button key={s} onClick={() => send(s)} className="rounded-full border border-sky-500/40 px-3 py-1 text-xs text-sky-200 hover:bg-sky-500/20">{s}</button>
            ))}
            <button onClick={() => setTablesOpen(true)} className="rounded-full border border-slate-600 px-3 py-1 text-xs text-slate-300 hover:bg-slate-800">Browse available tables →</button>
          </div>
        </div>
      )}

      <div className="flex-1 space-y-5 overflow-y-auto py-6">
        {messages.map((m) => (
          <ChatMessageView key={m.id} msg={m} conversationId={convId || ""}
            onResolved={(nm) => setMessages((prev) => [...prev, nm])}
            onSwitchView={(id, v) => setMessages((prev) => prev.map((x) => x.id === id ? { ...x, view: v } : x))}
            onFeedback={submitFeedback} />
        ))}
        {loading && (
          <div className="flex items-center gap-2 text-sm text-slate-400">
            <span className="h-3 w-3 animate-spin rounded-full border-2 border-slate-600 border-t-sky-400" />
            {stage ? `Working… (${stage})` : "Thinking…"}
          </div>
        )}
        {error && <p className="rounded-lg border border-red-500/40 bg-red-500/10 p-2 text-sm text-red-200">Error: {error}</p>}
        <div ref={bottom} />
      </div>

      {clarification.length > 0 && (
        <div className="mb-2 rounded-xl border border-amber-400/30 bg-amber-400/10 px-4 py-3 text-sm text-amber-100">
          <p className="font-medium">I need a little more detail:</p>
          <ul className="mt-1 list-disc pl-5">{clarification.map((q, i) => <li key={i}>{q}</li>)}</ul>
        </div>
      )}
      <div className="mb-3 flex gap-2 rounded-2xl border border-slate-700 bg-slate-900 p-2 focus-within:border-sky-400">
        <input ref={inputRef} value={input} onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && send()}
          placeholder={clarification.length ? "Answer the clarification above…" : "Ask a question about your data (English only)…"}
          className="flex-1 bg-transparent px-3 py-2 text-sm outline-none" />
        <button onClick={() => send()} disabled={loading || !input.trim()}
          className="rounded-xl bg-sky-500 px-5 py-2.5 text-sm font-semibold text-slate-950 disabled:opacity-50">
          {loading ? "…" : "Send"}
        </button>
      </div>
      <p className="mb-2 text-center text-[11px] text-slate-500">Answers are generated from your connected data.</p>
      {tablesOpen && (
        <aside className="fixed inset-y-0 right-0 z-40 flex w-full max-w-md flex-col border-l border-slate-800 bg-slate-950/95 p-4 shadow-2xl backdrop-blur">
          <div className="flex items-center">
            <h2 className="mr-auto text-sm font-semibold">Available tables</h2>
            <button onClick={() => setTablesOpen(false)} className="rounded-md border border-slate-700 px-2 py-0.5 text-xs text-slate-300 hover:bg-slate-800">Close</button>
          </div>
          <p className="mt-1 text-xs text-slate-400">Expand a table to see its columns, then ask a question about it.</p>
          <div className="min-h-0 flex-1 overflow-y-auto">
            <SchemaExplorer onPick={(table) => {
              setInput(`Using ${table.replace(/^dg_/, "").replaceAll("_", " ")}, `);
              setTablesOpen(false);
              setTimeout(() => inputRef.current?.focus(), 0);
            }} />
          </div>
        </aside>
      )}
      {dashboardOpen && <DashboardPanel onClose={() => setDashboardOpen(false)} onOpenSession={loadConversation} />}
    </main>
  );
}

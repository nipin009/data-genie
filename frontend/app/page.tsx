"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { PanelLeftOpen, Plus } from "lucide-react";
import type { ChatMessage, ChatResponsePayload, DomainPayload, HistoryMessagePayload, ModelOption, ModelProvider, TableChange } from "../lib/types";
import { decideTableChange, explainSql, getDomain, getHistory, getModels, postFeedback, streamChat } from "../lib/api";
import Sidebar from "../components/shell/Sidebar";
import AnswerCard from "../components/chat/AnswerCard";
import Composer, { type ComposerHandle } from "../components/chat/Composer";
import EmptyState from "../components/chat/EmptyState";
import Inspector from "../components/chat/Inspector";

const CONVERSATION_KEY = "data_genie_conversation_id";
const MODEL_KEY = "data_genie_model";

const newId = (p: string) => `${p}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;

function fromPayload(r: Partial<ChatResponsePayload> & { repair_count?: number; trace?: { llm_calls?: number } }): Partial<ChatMessage> {
  return {
    content: r.answer ?? "",
    classification: r.classification,
    interpretation: r.interpretation,
    sql: r.sql ?? null,
    sqlRepaired: r.repaired ?? Boolean(r.repair_count),
    cached: r.cached,
    columns: r.columns ?? [],
    rows: r.rows ?? [],
    rowCount: r.row_count,
    truncated: r.truncated,
    chart: r.chart,
    clarificationQuestions: r.clarification_questions ?? [],
    selectedTables: r.selected_tables ?? [],
    validationError: r.validation_error ?? null,
    errorCode: r.error_code ?? null,
    model: r.model,
    llmCalls: r.llm_calls ?? r.trace?.llm_calls ?? 0,
    followUps: r.follow_ups ?? [],
    requestId: r.request_id,
    warnings: r.warnings ?? [],
    answerSource: r.answer_source ?? null,
    verifiedExample: r.verified_example ?? null,
    consensus: r.consensus ?? null,
    checks: r.checks ?? [],
    assumptions: r.assumptions ?? [],
    confidence: r.confidence ?? null,
    tableChange: r.table_change ?? null,
    investigation: r.investigation ?? [],
    ...(r.steps?.length ? { steps: r.steps } : {}),
  };
}

function fromHistory(history: HistoryMessagePayload[]): ChatMessage[] {
  let lastQuestion = "";
  return history.map((m, i) => {
    if (m.role === "user") {
      lastQuestion = m.content;
      return { id: `h-u-${i}`, role: "user", content: m.content };
    }
    return { id: `h-a-${i}`, role: "assistant", status: "done", question: lastQuestion, feedbackMessageId: m.message_id,
      ...fromPayload(m.metadata ?? {}), content: m.content } as ChatMessage;
  });
}

export default function ChatPage() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [convId, setConvId] = useState<string | undefined>();
  const [input, setInput] = useState("");
  const [models, setModels] = useState<ModelOption[]>([]);
  const [model, setModel] = useState<ModelProvider | undefined>();
  const [domain, setDomain] = useState<DomainPayload | null>(null);
  const [inspect, setInspect] = useState<ChatMessage | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [refreshKey, setRefreshKey] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<(() => void) | null>(null);
  const liveIdRef = useRef<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const composer = useRef<ComposerHandle>(null);
  // After sending, the new question is scrolled to the top of the view (like a chat app) and the
  // answer fills in below it, so the SQL never scrolls away while results arrive.
  const anchorRef = useRef<string | null>(null);

  const patch = useCallback((id: string, update: Partial<ChatMessage> | ((m: ChatMessage) => Partial<ChatMessage>)) => {
    setMessages((all) => all.map((m) => (m.id === id ? { ...m, ...(typeof update === "function" ? update(m) : update) } : m)));
  }, []);

  useEffect(() => {
    getDomain().then(setDomain).catch(() => setDomain(null));
    getModels().then((r) => {
      setModels(r.models);
      const saved = localStorage.getItem(MODEL_KEY);
      const usable = (id?: string | null) => r.models.find((m) => m.id === id && m.available)?.id;
      setModel(usable(saved) ?? usable(r.default) ?? r.models.find((m) => m.available)?.id);
    }).catch(() => setModels([]));
    const params = new URLSearchParams(window.location.search);
    if (params.get("new")) {
      localStorage.removeItem(CONVERSATION_KEY);
      window.history.replaceState(null, "", "/");
      const draft = sessionStorage.getItem("dg.draft");
      if (draft) { sessionStorage.removeItem("dg.draft"); setInput(draft); }
      return;
    }
    const wanted = params.get("c") || localStorage.getItem(CONVERSATION_KEY);
    if (wanted) void openConversation(wanted);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const id = anchorRef.current;
    if (!id) return;
    anchorRef.current = null;
    const el = scroller.current?.querySelector(`[data-mid="${id}"]`);
    el?.scrollIntoView({ block: "start", behavior: id.startsWith("u-") ? "smooth" : "auto" });
  }, [messages]);

  function rememberConversation(id: string | undefined) {
    setConvId(id);
    if (id) {
      localStorage.setItem(CONVERSATION_KEY, id);
      window.history.replaceState(null, "", `/?c=${encodeURIComponent(id)}`);
    } else {
      localStorage.removeItem(CONVERSATION_KEY);
      window.history.replaceState(null, "", "/");
    }
  }

  async function openConversation(id: string) {
    if (busy) return;
    setError(null);
    try {
      const history = await getHistory(id);
      const restored = fromHistory(history);
      setMessages(restored);
      rememberConversation(id);
      anchorRef.current = [...restored].reverse().find((m) => m.role === "user")?.id ?? null;
    } catch (e) {
      localStorage.removeItem(CONVERSATION_KEY);
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  function newChat() {
    if (busy) stop();
    setMessages([]);
    setInspect(null);
    setError(null);
    rememberConversation(undefined);
    setTimeout(() => composer.current?.focus(), 0);
  }

  /** Put a suggestion in the question box for the user to edit or send. */
  function draft(text: string) {
    setInput(text);
    composer.current?.focus();
  }

  function chooseModel(id: ModelProvider) {
    setModel(id);
    localStorage.setItem(MODEL_KEY, id);
  }

  function stop() {
    abortRef.current?.();
    abortRef.current = null;
    const id = liveIdRef.current;
    if (id) patch(id, { status: "stopped", stage: null });
    liveIdRef.current = null;
    setBusy(false);
  }

  function send(text?: string, modelOverride?: ModelProvider) {
    const question = (text ?? input).trim();
    if (!question || busy) return;
    setError(null);
    setInput("");
    const assistantId = newId("a");
    const userId = newId("u");
    anchorRef.current = userId;
    const started = performance.now();
    liveIdRef.current = assistantId;
    setBusy(true);
    setMessages((all) => [...all,
      { id: userId, role: "user", content: question },
      { id: assistantId, role: "assistant", content: "", status: "streaming", question, steps: [], stage: "connecting" }]);

    abortRef.current = streamChat(question, convId, modelOverride ?? model, {
      onStatus: (stage) => patch(assistantId, { stage }),
      onStep: (step) => patch(assistantId, (m) => ({ steps: [...(m.steps ?? []).filter((s) => s.node !== step.node), step], waitSeconds: null })),
      onThought: (text) => patch(assistantId, (m) => ({ thoughts: [...(m.thoughts ?? []), text], waitSeconds: null })),
      onWait: (w) => patch(assistantId, { waitSeconds: w.seconds }),
      onPlan: (p) => patch(assistantId, { interpretation: p.interpretation || undefined, selectedTables: p.tables }),
      onSql: (s) => patch(assistantId, { sql: s.sql, selectedTables: s.tables, sqlRepaired: s.repaired, cached: s.cached }),
      onResult: (r) => patch(assistantId, { columns: r.columns, rows: r.rows, rowCount: r.row_count, truncated: r.truncated, chart: r.chart }),
      onFinal: (payload) => {
        if (payload.conversation_id) rememberConversation(payload.conversation_id);
        patch(assistantId, (m) => ({
          ...fromPayload(payload), status: "done", stage: null, waitSeconds: null,
          feedbackMessageId: payload.assistant_message_id, elapsedMs: performance.now() - started,
          steps: payload.steps?.length ? payload.steps : m.steps,
        }));
        const decided = payload.table_change?.resolves;
        if (decided) markChange(decided.message_id, decided);
        abortRef.current = null;
        liveIdRef.current = null;
        setBusy(false);
        setRefreshKey((k) => k + 1);
      },
      onError: (message) => {
        patch(assistantId, { status: "error", stage: null, validationError: message });
        abortRef.current = null;
        liveIdRef.current = null;
        setBusy(false);
      },
    });
  }

  function markChange(messageId: string, outcome: Pick<TableChange, "status" | "result">) {
    setMessages((all) => all.map((m) => (m.feedbackMessageId === messageId && m.tableChange
      ? { ...m, tableChange: { ...m.tableChange, status: outcome.status, result: outcome.result } } : m)));
  }

  async function decideChange(messageId: string, decision: "approve" | "reject") {
    setError(null);
    try {
      markChange(messageId, await decideTableChange(messageId, decision));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function feedback(messageId: string, rating: "up" | "down", comment?: string) {
    try {
      await postFeedback(messageId, rating, comment);
      setMessages((all) => all.map((m) => (m.feedbackMessageId === messageId ? { ...m, feedbackRating: rating } : m)));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const last = [...messages].reverse().find((m) => m.role === "assistant");
  const awaitingClarification = last?.classification === "ambiguous" && last.status === "done";
  const change = last?.status === "done" ? last.tableChange?.status : undefined;
  const placeholder = change === "pending" ? "Reply yes or no, or say what to adjust…"
    : change === "need_info" ? "Tell me the missing details…" : awaitingClarification ? "Answer the questions above…"
    : messages.length ? "Ask a follow-up, e.g. “only for Brooklyn” or “by quarter”…" : "Ask a question about your data…";

  return (
    <div className="flex h-screen overflow-hidden">
      {sidebarOpen && (
        <div className="hidden md:block">
          <Sidebar activeId={convId} refreshKey={refreshKey} onSelect={openConversation} onNew={newChat} onClose={() => setSidebarOpen(false)} />
        </div>
      )}
      <main className="relative flex min-w-0 flex-1 flex-col bg-grid">
        <header className="flex h-12 shrink-0 items-center gap-2 border-b border-line/60 bg-ink/70 px-3 backdrop-blur">
          {!sidebarOpen && (
            <button type="button" onClick={() => setSidebarOpen(true)} aria-label="Show sidebar" className="hidden rounded-lg p-1.5 text-fg-subtle hover:bg-surface-2 hover:text-fg md:block"><PanelLeftOpen size={16} /></button>
          )}
          <button type="button" onClick={newChat} aria-label="New question" className="rounded-lg p-1.5 text-fg-subtle hover:bg-surface-2 hover:text-fg md:hidden"><Plus size={16} /></button>
          <p className="min-w-0 truncate text-[13px] text-fg-muted">
            {messages.find((m) => m.role === "user")?.content ?? "New question"}
          </p>
          {domain?.as_of && <span className="ml-auto hidden text-[12.5px] text-fg-subtle sm:block" title="Relative dates are measured from this day">data as of {domain.as_of}</span>}
        </header>

        <div ref={scroller} className="flex min-h-0 flex-1 flex-col overflow-y-auto">
          {messages.length === 0 ? (
            <EmptyState domain={domain} onAsk={(q) => send(q)} onDraft={draft} />
          ) : (
            <div className="mx-auto w-full max-w-[860px] space-y-7 px-4 py-6">
              {messages.map((m, i) => m.role === "user" ? (
                <div key={m.id} data-mid={m.id} className="flex scroll-mt-4 justify-end animate-rise">
                  <p className="max-w-[80%] whitespace-pre-wrap rounded-2xl border border-line-strong bg-note-3 px-5 py-2.5 text-[15px] shadow-sketch text-fg">{m.content}</p>
                </div>
              ) : (
                <div key={m.id} style={i === messages.length - 1 ? { minHeight: "calc(100vh - 290px)" } : undefined}>
                  <AnswerCard msg={m} models={models} onFeedback={feedback} onDecide={decideChange}
                    onFollowUp={(q) => send(q)} onRetry={(q, id) => send(q, id)} onInspect={setInspect} onDraft={draft}
                    onExplain={async (sql, q) => (await explainSql(sql, q, model)).explanation} />
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="shrink-0 px-4 pb-4 pt-2">
          <div className="mx-auto w-full max-w-[860px]">
            {error && <p className="mb-2 rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-[13px] text-bad">{error}</p>}
            <Composer ref={composer} value={input} onChange={setInput} onSend={() => send()} onStop={stop} busy={busy}
              models={models} model={model} onModel={chooseModel} placeholder={placeholder} />
            <p className="mt-1.5 text-center text-[12px] text-fg-subtle">Questions are read-only. Your own tables change only after you approve.</p>
          </div>
        </div>
      </main>
      {inspect && <Inspector msg={inspect} onClose={() => setInspect(null)} />}
    </div>
  );
}

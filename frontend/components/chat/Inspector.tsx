"use client";
import { useState } from "react";
import { BadgeCheck, X } from "lucide-react";
import type { ChatMessage } from "../../lib/types";
import { addVerifiedExample } from "../../lib/api";
import { ms, modelName } from "../../lib/format";
import { Button } from "../ui/Button";
import SqlBlock from "./SqlBlock";
import ResultTable from "./ResultTable";

/** Side panel with everything about one answer: full results, SQL and timings. */
export default function Inspector({ msg, onClose }: { msg: ChatMessage; onClose: () => void }) {
  const facts: Array<[string, string]> = [
    ["Model", modelName(msg.model) || "none"],
    ["Model calls", String(msg.llmCalls ?? 0)],
    ["Rows", `${msg.rowCount ?? msg.rows?.length ?? 0}${msg.truncated ? " (truncated)" : ""}`],
    ["Outcome", msg.classification ?? "—"],
    ["Request", msg.requestId ?? "—"],
  ];
  return (
    <aside className="fixed inset-y-0 right-0 z-40 flex w-full max-w-xl flex-col border-l border-line bg-surface-1 shadow-2xl animate-rise">
      <header className="flex items-center gap-2 border-b border-line px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="font-mono text-[10.5px] uppercase tracking-wider text-fg-subtle">Details</p>
          <p className="truncate text-[14px] font-medium text-fg">{msg.question}</p>
        </div>
        <button type="button" onClick={onClose} aria-label="Close" className="rounded-lg p-1.5 text-fg-muted hover:bg-surface-2"><X size={16} /></button>
      </header>
      <div className="flex-1 space-y-5 overflow-y-auto p-4">
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {facts.map(([k, v]) => (
            <div key={k} className="rounded-lg border border-line px-3 py-2">
              <dt className="text-[11px] text-fg-subtle">{k}</dt>
              <dd className="truncate font-mono text-[12.5px] text-fg" title={v}>{v}</dd>
            </div>
          ))}
        </dl>
        {(msg.steps?.length ?? 0) > 0 && (
          <section>
            <h3 className="mb-2 font-mono text-[11px] uppercase tracking-wider text-fg-subtle">Time per step</h3>
            <div className="space-y-1.5">
              {(() => {
                const max = Math.max(...msg.steps!.map((s) => s.ms ?? 0), 1);
                return msg.steps!.map((s) => (
                  <div key={s.node} className="flex items-center gap-2 text-[12px]">
                    <span className="w-20 shrink-0 text-fg-muted">{s.label}</span>
                    <span className="h-2 flex-1 overflow-hidden rounded-full bg-surface-2">
                      <span className="block h-full rounded-full bg-accent/70" style={{ width: `${((s.ms ?? 0) / max) * 100}%` }} />
                    </span>
                    <span className="w-14 shrink-0 text-right font-mono text-fg-subtle">{ms(s.ms)}</span>
                  </div>
                ));
              })()}
            </div>
          </section>
        )}
        {msg.sql && (
          <section>
            <h3 className="mb-2 font-mono text-[11px] uppercase tracking-wider text-fg-subtle">SQL</h3>
            <SqlBlock sql={msg.sql} tables={msg.selectedTables} repaired={msg.sqlRepaired} cached={msg.cached} />
          </section>
        )}
        {(msg.rows?.length ?? 0) > 0 && (
          <section>
            <h3 className="mb-2 font-mono text-[11px] uppercase tracking-wider text-fg-subtle">All rows</h3>
            <ResultTable columns={msg.columns ?? []} rows={msg.rows ?? []} pageSize={25} />
          </section>
        )}
        {msg.sql && msg.feedbackMessageId && msg.answerSource !== "verified" && (msg.rows?.length ?? 0) > 0 && (
          <VerifySection messageId={msg.feedbackMessageId} question={msg.question ?? ""} />
        )}
      </div>
    </aside>
  );
}

/** Admins confirm a correct answer: the same question is then answered from it, and similar ones learn from it. */
function VerifySection({ messageId, question }: { messageId: string; question: string }) {
  const [text, setText] = useState(question);
  const [state, setState] = useState<{ kind: "idle" | "saving" | "saved" | "error"; message?: string }>({ kind: "idle" });
  async function save() {
    setState({ kind: "saving" });
    try {
      await addVerifiedExample(messageId, text.trim() || undefined);
      setState({ kind: "saved" });
    } catch (e) {
      setState({ kind: "error", message: e instanceof Error ? e.message : String(e) });
    }
  }
  return (
    <section className="rounded-lg border border-line p-3">
      <h3 className="mb-1 font-mono text-[11px] uppercase tracking-wider text-fg-subtle">Verified example (admins)</h3>
      <p className="mb-2 text-[12.5px] text-fg-muted">
        If this answer is right, save its question and SQL as a verified example. It is checked first: it must run,
        return data and stay clear of the benchmark questions.
      </p>
      <div className="flex gap-2">
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={500} aria-label="Question to store"
          className="h-8 min-w-0 flex-1 rounded-lg border border-line bg-surface-1 px-3 text-[13px] outline-none focus:border-accent/60" />
        <Button variant="outline" onClick={save} disabled={state.kind === "saving" || state.kind === "saved"}>
          <BadgeCheck size={14} /> {state.kind === "saved" ? "Saved" : state.kind === "saving" ? "Checking…" : "Save"}
        </Button>
      </div>
      {state.kind === "error" && <p className="mt-2 text-[12.5px] text-bad">{state.message}</p>}
      {state.kind === "saved" && <p className="mt-2 text-[12.5px] text-ok">Saved. The same question is now answered from it.</p>}
    </section>
  );
}

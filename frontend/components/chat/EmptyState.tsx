"use client";
import { ArrowUpRight, CalendarClock, Database, Table2 } from "lucide-react";
import type { DomainPayload } from "../../lib/types";

const FALLBACK = ["What tables are available?", "What can you tell me about this data?"];

/** First screen: what the data is, and questions that are known to work on it. */
export default function EmptyState({ domain, onAsk }: { domain: DomainPayload | null; onAsk: (q: string) => void }) {
  const examples = domain?.example_questions?.length ? domain.example_questions : FALLBACK;
  return (
    <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col justify-center px-4 py-10">
      <p className="font-mono text-[12px] uppercase tracking-[0.18em] text-accent-fg">Data Genie</p>
      <h1 className="mt-2 text-[30px] font-semibold leading-tight tracking-tight text-fg">
        Ask your warehouse anything<span className="ml-1 inline-block h-[0.9em] w-[3px] translate-y-[3px] animate-blink bg-accent" />
      </h1>
      <p className="mt-2 max-w-xl text-[15px] text-fg-muted">
        {domain?.summary || "Questions in plain English become checked, read-only SQL. You see the query, the chart and the answer."}
      </p>
      {domain && (
        <div className="mt-4 flex flex-wrap gap-2 font-mono text-[11.5px] text-fg-muted">
          <span className="flex items-center gap-1.5 rounded-md border border-line bg-surface-1 px-2 py-1"><Database size={12} /> {domain.subject}</span>
          <span className="flex items-center gap-1.5 rounded-md border border-line bg-surface-1 px-2 py-1"><Table2 size={12} /> {domain.tables} tables</span>
          {domain.as_of && <span className="flex items-center gap-1.5 rounded-md border border-line bg-surface-1 px-2 py-1" title="Relative dates such as 'last year' are measured from this day">
            <CalendarClock size={12} /> today = {domain.as_of}</span>}
        </div>
      )}
      <div className="mt-8 grid gap-2 sm:grid-cols-2">
        {examples.map((q, i) => (
          <button key={q} type="button" onClick={() => onAsk(q)}
            className="group flex items-start gap-3 rounded-xl border border-line bg-surface-1 px-4 py-3 text-left transition-colors hover:border-accent/50 hover:bg-accent/5">
            <span className="mt-0.5 font-mono text-[11px] text-fg-subtle">Q{i + 1}</span>
            <span className="flex-1 text-[13.5px] text-fg">{q}</span>
            <ArrowUpRight size={15} className="mt-0.5 text-fg-subtle transition-colors group-hover:text-accent-fg" />
          </button>
        ))}
      </div>
    </div>
  );
}

"use client";
import { X } from "lucide-react";
import type { ChatMessage } from "../../lib/types";
import { ms, modelName } from "../../lib/format";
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
      </div>
    </aside>
  );
}

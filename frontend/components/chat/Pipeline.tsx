"use client";
import { useState } from "react";
import { Check, ChevronDown, X } from "lucide-react";
import type { Investigation, Step } from "../../lib/types";
import { ms } from "../../lib/format";

// The workflow's main path, in order. Repair and cache steps are shown only when they happen.
const PATH = [
  { node: "classify", label: "Understand" },
  { node: "retrieve", label: "Plan" },
  { node: "generate", label: "Write SQL" },
  { node: "validate", label: "Validate" },
  { node: "execute", label: "Run query" },
];
const STAGE_TO_NODE: Record<string, string> = {
  checking_cache: "cache_lookup", classifying: "classify", planning: "retrieve", generating: "generate",
  investigating: "investigate", validating: "validate", repairing: "repair", executing: "execute",
};

/** The query's journey as a horizontal chain: Understand → Plan → Write SQL → Validate → Run. */
export default function Pipeline({ steps, live, stage, summary, thoughts, investigation }: {
  steps: Step[]; live: boolean; stage?: string | null; summary: string; thoughts?: string[]; investigation?: Investigation[];
}) {
  const [open, setOpen] = useState(false);
  const done = new Map(steps.map((s) => [s.node, s]));
  // A cache hit skips straight from the cache to running the stored, re-validated query.
  const cacheHit = done.has("cache_lookup") && !done.has("classify") && (done.has("execute") || stage === "executing");
  // With the answering loop, looking things up and trying queries take the place of writing one query.
  const investigates = done.has("investigate") || (thoughts?.length ?? 0) > 0;
  const chain = cacheHit ? [{ node: "cache_lookup", label: "Cache hit" }, { node: "execute", label: "Run query" }]
    : investigates ? PATH.map((p) => (p.node === "generate" ? { node: "investigate", label: "Look, try, check" } : p)) : PATH;
  const extra = steps.filter((s) => s.node !== "cache_lookup" && !chain.some((p) => p.node === s.node));
  // The step in progress is the first one on the path that has not finished yet.
  const current = live ? chain.find((p) => !done.has(p.node))?.node ?? STAGE_TO_NODE[stage ?? ""] : null;
  const visible = live || open;

  return (
    <div className="font-mono text-[11.5px]">
      {!live && (
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
          className="flex items-center gap-1.5 text-fg-subtle hover:text-fg-muted">
          <span className="flex h-4 w-4 items-center justify-center rounded-full bg-ok/15 text-ok"><Check size={10} strokeWidth={3} /></span>
          {summary}
          <ChevronDown size={12} className={`transition-transform ${open ? "" : "-rotate-90"}`} />
        </button>
      )}
      {visible && (
        <ol className={`flex flex-wrap items-center gap-x-1 gap-y-1.5 ${live ? "" : "mt-2"}`}>
          {chain.map((p, i) => {
            const s = done.get(p.node);
            const failed = s && s.ok === false;
            const isCurrent = current === p.node;
            return (
              <li key={p.node} className="flex items-center gap-1">
                {i > 0 && <span className={`h-px w-4 ${s || isCurrent ? "bg-accent/50" : "bg-line-strong"}`} />}
                <span className={`flex items-center gap-1.5 rounded-full border px-2 py-0.5 ${
                  failed ? "border-warn/40 text-warn" : s ? "border-accent/30 bg-accent/5 text-fg-muted"
                    : isCurrent ? "border-accent/50 text-fg" : "border-line text-fg-subtle/70"}`}>
                  {failed ? <X size={10} /> : s ? <Check size={10} className="text-accent-fg" />
                    : isCurrent ? <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-accent" />
                      : <span className="h-1.5 w-1.5 rounded-full bg-line-strong" />}
                  <span className={isCurrent ? "text-shimmer" : ""}>{p.label}</span>
                  {s?.ms != null && <span className="text-fg-subtle">{ms(s.ms)}</span>}
                </span>
              </li>
            );
          })}
          {extra.map((s) => (
            <li key={s.node} className="flex items-center gap-1">
              <span className="h-px w-4 bg-line-strong" />
              <span className="flex items-center gap-1 rounded-full border border-warn/30 px-2 py-0.5 text-warn">
                {s.label}{s.ms != null && <span className="text-fg-subtle">{ms(s.ms)}</span>}
              </span>
            </li>
          ))}
        </ol>
      )}
      {live && (thoughts?.length ?? 0) > 0 && (
        <ul className="mt-2 space-y-0.5 text-fg-muted" aria-live="polite">
          {thoughts!.map((t, i) => (
            <li key={i} className={i === thoughts!.length - 1 ? "text-shimmer" : ""}>· {t}</li>
          ))}
        </ul>
      )}
      {!live && open && (investigation?.length ?? 0) > 0 && (
        <ol className="mt-2 space-y-1 border-l border-line pl-3 text-fg-muted">
          {investigation!.map((s, i) => (
            <li key={i}>
              {s.note}
              <span className="text-fg-subtle">
                {s.kind === "look_up" ? ` (looked up ${(s.words ?? []).join(", ")})`
                  : s.ok ? ` (query, ${s.rows} row${s.rows === 1 ? "" : "s"})` : " (query rejected, tried again)"}
              </span>
              {s.sql && (
                <details>
                  <summary className="cursor-pointer select-none text-fg-subtle hover:text-fg">SQL</summary>
                  <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words text-[11px] text-fg-subtle">{s.sql}</pre>
                </details>
              )}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

"use client";
import { GitCompareArrows, Info, ShieldCheck, TriangleAlert } from "lucide-react";
import type { AnswerSource, ChatMessage } from "../../lib/types";
import { Badge } from "../ui/Button";

const SOURCE: Record<AnswerSource, { label: string; title: string }> = {
  verified: { label: "Verified example", title: "The SQL of a reviewed question/SQL pair" },
  compiled: { label: "Governed definitions", title: "SQL built by code from the semantic model's measures and dimensions" },
  generated: { label: "Model-written SQL", title: "SQL written by the model and checked by the guardrails" },
  cached: { label: "Cached", title: "A query answered and checked earlier" },
};

const LEVEL = {
  high: { tone: "ok", label: "High confidence" },
  medium: { tone: "accent", label: "Medium confidence" },
  low: { tone: "warn", label: "Low confidence" },
} as const;

// Shown elsewhere: the empty-result diagnosis is already part of the answer text.
const IN_ANSWER = new Set(["empty_diagnosis"]);
const SERIOUS = new Set(["share_out_of_range", "negative_count"]);

/** Where the answer came from, how far to trust it, and what it took for granted. */
export default function TrustPanel({ msg }: { msg: ChatMessage }) {
  const source = msg.answerSource ? SOURCE[msg.answerSource] : null;
  const level = msg.confidence ? LEVEL[msg.confidence.level] : null;
  const other = msg.consensus?.agree === false ? msg.consensus.alternative : null;
  const checks = (msg.checks ?? []).filter((c) => !IN_ANSWER.has(c.code));
  const assumptions = msg.assumptions ?? [];
  if (!source && !level && !other && !checks.length && !assumptions.length) return null;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-1.5">
        {level && (
          <Badge tone={level.tone} title={msg.confidence!.reasons.join("\n")}>
            <ShieldCheck size={11} /> {level.label}
          </Badge>
        )}
        {source && (
          <Badge title={msg.verifiedExample ? `${source.title}: "${msg.verifiedExample}"` : source.title}>{source.label}</Badge>
        )}
        {msg.consensus?.agree === true && (
          <Badge tone="ok" title="Independently written queries returned the same rows">
            <GitCompareArrows size={11} /> {msg.consensus.candidates} queries agree
          </Badge>
        )}
      </div>

      {other && (
        <div className="flex gap-2 rounded-lg border border-warn/30 bg-warn/5 px-3 py-2 text-[12.5px] text-fg">
          <GitCompareArrows size={14} className="mt-0.5 shrink-0 text-warn" />
          <p>
            Another reading of the question gives a different result
            {other.reading ? <> (it <span className="font-mono text-[12px]">{other.reading}</span>)</> : null}
            {`, ${other.row_count} row${other.row_count === 1 ? "" : "s"}. `}
            If that is what you meant, rephrase the question to say so.
          </p>
        </div>
      )}

      {checks.map((c) => (
        <p key={c.code + c.message}
          className={`flex items-start gap-1.5 text-[12.5px] ${SERIOUS.has(c.code) ? "text-bad" : "text-fg-muted"}`}>
          {SERIOUS.has(c.code) ? <TriangleAlert size={13} className="mt-0.5 shrink-0" /> : <Info size={13} className="mt-0.5 shrink-0" />}
          {c.message}
        </p>
      ))}

      {assumptions.length > 0 && (
        <details className="group/assume text-[12.5px] text-fg-muted">
          <summary className="cursor-pointer select-none text-fg-subtle hover:text-fg">
            Assumptions ({assumptions.length})
          </summary>
          <ul className="mt-1 space-y-0.5 pl-4">
            {assumptions.map((a) => <li key={a} className="list-disc">{a}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

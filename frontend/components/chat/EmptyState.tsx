"use client";
import { useState } from "react";
import type { DomainPayload } from "../../lib/types";
import Genie from "../sketch/Genie";

const FALLBACK = ["What tables are available?", "What can you tell me about this data?"];
const NOTES = ["bg-note-1", "bg-note-2", "bg-note-3", "bg-note-4"];
const TILTS = ["-1.6deg", "1.2deg", "-0.7deg", "1.8deg", "-1.2deg"];

/** First screen: the genie, what the data is, and questions that are known to work on it. */
export default function EmptyState({ domain, onAsk, onDraft }: {
  domain: DomainPayload | null; onAsk: (q: string) => void; onDraft: (q: string) => void;
}) {
  const examples = domain?.example_questions?.length ? domain.example_questions : FALLBACK;
  const [rubs, setRubs] = useState(0);
  const [wish, setWish] = useState<number | null>(null);

  function rub() {
    // Always a different question from the last one.
    const step = 1 + Math.floor(Math.random() * (examples.length - 1));
    const next = wish === null ? Math.floor(Math.random() * examples.length) : (wish + step) % examples.length;
    setWish(next);
    setRubs((n) => n + 1);
    onDraft(examples[next]);
  }

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-1 flex-col justify-center px-5 py-8">
      <div className="flex flex-col items-center gap-x-8 gap-y-4 sm:flex-row">
        <button type="button" onClick={rub} aria-label="Rub the lamp for a question idea"
          className="group shrink-0 rounded-lg px-2 text-center outline-none focus-visible:ring-2 focus-visible:ring-accent">
          <span key={rubs} className={`block ${rubs ? "animate-hop" : ""}`}><Genie mood={rubs ? "happy" : "idle"} size={160} /></span>
          <span className="mt-1 block text-[13px] text-fg-muted underline decoration-dashed underline-offset-4 group-hover:text-accent-fg">
            {rubs ? "Rub again for another" : "Rub the lamp for an idea"}
          </span>
        </button>
        <div className="min-w-0 text-center sm:text-left">
          <h1 className="font-hand text-[36px] font-bold leading-[1.15] text-fg sm:text-[44px]">
            Ask your data{" "}
            <span className="relative inline-block">anything
              <svg viewBox="0 0 200 14" preserveAspectRatio="none" aria-hidden className="absolute -bottom-2 left-0 h-3 w-full text-accent">
                <path d="M3 9 Q28 1 52 8 T102 7 T150 8 T197 5" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" />
              </svg>
            </span>
          </h1>
          <p className="mt-4 max-w-xl text-[15px] leading-relaxed text-fg-muted">
            {domain?.summary || "Questions in plain English become checked, read-only SQL. You see the query, the chart and the answer."}
          </p>
          {domain?.as_of && (
            <p className="mt-1.5 text-[13.5px] text-fg-subtle">{domain.tables} tables. In this data, today is {domain.as_of}.</p>
          )}
        </div>
      </div>
      <div className="mt-10 grid gap-x-5 gap-y-6 sm:grid-cols-2 lg:grid-cols-3">
        {examples.map((q, i) => (
          <button key={q} type="button" onClick={() => onAsk(q)} style={{ "--tilt": TILTS[i % TILTS.length] } as React.CSSProperties}
            className={`sticky-note min-h-[84px] px-4 pb-3 pt-4 text-left text-[15px] leading-snug text-fg shadow-sketch outline-none hover:shadow-sketch-lg focus-visible:ring-2 focus-visible:ring-accent ${NOTES[i % NOTES.length]}`}>
            {q}
          </button>
        ))}
      </div>
    </div>
  );
}

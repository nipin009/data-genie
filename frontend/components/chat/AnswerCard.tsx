"use client";
import { useState } from "react";
import { Check, Clock, Copy, CornerDownRight, HelpCircle, PanelRight, RefreshCw, ShieldAlert, ThumbsDown, ThumbsUp, TriangleAlert } from "lucide-react";
import type { ChatMessage, ModelOption } from "../../lib/types";
import { modelName, ms } from "../../lib/format";
import Pipeline from "./Pipeline";
import SqlBlock from "./SqlBlock";
import ResultView from "./ResultView";
import Markdown from "./Markdown";
import TrustPanel from "./TrustPanel";
import TableChangeCard from "./TableChangeCard";
import { Badge, Button } from "../ui/Button";
import { GenieFace, type Mood } from "../sketch/Genie";

const REFUSALS = new Set(["unsupported", "unrelated"]);

export default function AnswerCard({ msg, models, onFeedback, onFollowUp, onRetry, onInspect, onExplain, onDraft, onDecide }: {
  msg: ChatMessage;
  models: ModelOption[];
  onFeedback: (messageId: string, rating: "up" | "down", comment?: string) => void;
  onFollowUp: (question: string) => void;
  onRetry: (question: string, model: ModelOption["id"]) => void;
  onInspect: (msg: ChatMessage) => void;
  onDraft: (text: string) => void;
  onDecide: (messageId: string, decision: "approve" | "reject") => Promise<void>;
  onExplain: (sql: string, question: string) => Promise<string>;
}) {
  const live = msg.status === "streaming";
  const [copied, setCopied] = useState(false);
  const [askComment, setAskComment] = useState(false);
  const [comment, setComment] = useState("");
  const hasRows = (msg.rows?.length ?? 0) > 0 && (msg.columns?.length ?? 0) > 0;
  const usedSql = Boolean(msg.sql) || live;
  const steps = msg.steps ?? [];
  const totalMs = msg.elapsedMs ?? steps.reduce((a, s) => a + (s.ms ?? 0), 0);
  const summary = [
    msg.status === "stopped" ? "Stopped" : msg.status === "error" ? "Failed" : msg.sql ? "Answered" : "Done",
    totalMs ? `in ${ms(totalMs)}` : "",
    msg.llmCalls ? `· ${msg.llmCalls} model call${msg.llmCalls === 1 ? "" : "s"}` : "· no model call",
  ].filter(Boolean).join(" ");
  const answeredBy = msg.model?.split(":")[0];
  const otherModel = models.find((m) => m.available && m.id !== answeredBy && msg.model);
  const isRefusal = REFUSALS.has(msg.classification ?? "") || Boolean(msg.errorCode && !hasRows);

  const mood: Mood = live ? "thinking" : msg.feedbackRating === "up" ? "happy"
    : msg.feedbackRating === "down" || isRefusal || msg.status === "error" || msg.classification === "ambiguous" ? "puzzled" : "idle";

  async function copyAnswer() {
    await navigator.clipboard.writeText(msg.content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  }

  return (
    <article className="group flex gap-3 animate-rise">
      <GenieFace mood={mood} size={38} />
      <div className="min-w-0 flex-1 space-y-3">
        {(usedSql || steps.length > 0) && <Pipeline steps={steps} live={live} stage={msg.stage} summary={summary}
          thoughts={msg.thoughts} investigation={msg.investigation} />}

        {live && msg.waitSeconds ? (
          <p className="flex items-center gap-1.5 font-mono text-[11.5px] text-warn">
            <Clock size={12} /> Waiting about {Math.ceil(msg.waitSeconds)}s for the hosted model's per-minute quota…
          </p>
        ) : null}

        {msg.interpretation && (
          <p className="flex items-start gap-1.5 text-[13px] text-fg-muted">
            <CornerDownRight size={14} className="mt-0.5 shrink-0 text-accent-fg" />
            <span><span className="text-fg-subtle">Read as </span><span className="font-mono text-[12.5px] text-fg">{msg.interpretation}</span></span>
          </p>
        )}

        {msg.sql && (
          <SqlBlock sql={msg.sql} tables={msg.selectedTables} repaired={msg.sqlRepaired} cached={msg.cached}
            live={live && !hasRows} onExplain={() => onExplain(msg.sql!, msg.question ?? "")} />
        )}
        {live && !msg.sql && usedSql && (
          <div className="h-24 animate-pulse rounded-xl border border-line bg-surface-2/40" aria-label="Writing SQL" />
        )}

        {hasRows && (
          <ResultView key={`${msg.id}-${msg.rows!.length}`} columns={msg.columns!} rows={msg.rows!} chart={msg.chart}
            truncated={msg.truncated} rowCount={msg.rowCount} question={msg.question} onDraft={live ? undefined : onDraft} />
        )}
        {live && msg.sql && !hasRows && (
          <div className="h-40 animate-pulse rounded-xl border border-line bg-surface-2/40" aria-label="Running query" />
        )}

        {msg.content && (
          isRefusal ? (
            <div className="flex gap-2.5 rounded-xl border border-warn/30 bg-warn/5 px-3.5 py-2.5 text-[14px]">
              <ShieldAlert size={16} className="mt-1 shrink-0 text-warn" />
              <div className="min-w-0">
                <div className="prose-answer text-fg"><Markdown text={msg.content} /></div>
                {msg.errorCode && <p className="mt-1 font-mono text-[11px] text-fg-subtle">code {msg.errorCode}{msg.requestId ? ` · request ${msg.requestId}` : ""}</p>}
              </div>
            </div>
          ) : (
            <div className="prose-answer text-[14.5px] text-fg"><Markdown text={msg.content} /></div>
          )
        )}

        {!live && msg.tableChange && msg.feedbackMessageId && (
          <TableChangeCard change={msg.tableChange} onDecide={(d) => onDecide(msg.feedbackMessageId!, d)} />
        )}

        {!live && msg.status === "done" && msg.sql && !isRefusal && <TrustPanel msg={msg} />}

        {msg.classification === "ambiguous" && (msg.clarificationQuestions?.length ?? 0) > 0 && (
          <div className="rounded-xl border border-accent/30 bg-accent/5 px-4 py-3">
            <p className="mb-1.5 flex items-center gap-1.5 text-[13px] font-medium text-accent-fg"><HelpCircle size={14} /> A little more detail, please</p>
            <ul className="space-y-1 text-[13.5px] text-fg">
              {msg.clarificationQuestions!.map((q, i) => <li key={i} className="flex gap-2"><span className="font-mono text-fg-subtle">{i + 1}.</span>{q}</li>)}
            </ul>
            <p className="mt-2 text-[12px] text-fg-subtle">Reply in the box below; your answer is merged with the original question.</p>
          </div>
        )}

        {msg.status === "error" && (
          <p className="flex items-center gap-1.5 rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-[13px] text-bad">
            <TriangleAlert size={14} /> {msg.validationError || "Something went wrong."}
          </p>
        )}
        {msg.status === "stopped" && <p className="font-mono text-[11.5px] text-fg-subtle">Stopped. The running query was cancelled.</p>}
        {msg.warnings?.some((w) => w.startsWith("small_cells_suppressed")) && (
          <p className="text-[12px] text-fg-subtle">Some small groups were hidden to protect privacy.</p>
        )}

        {!live && msg.status !== "error" && msg.status !== "stopped" && (
          <div className="flex flex-wrap items-center gap-1 pt-0.5">
            {msg.model && <Badge title="Model that answered">{modelName(msg.model)}</Badge>}
            {msg.feedbackMessageId && (
              <>
                <Button size="icon" aria-label="Helpful" title="Helpful" onClick={() => onFeedback(msg.feedbackMessageId!, "up")}
                  className={`relative ${msg.feedbackRating === "up" ? "text-ok" : ""}`}><ThumbsUp size={14} />
                  {msg.feedbackRating === "up" && [0, 60, 120, 180, 240, 300].map((a) => (
                    <span key={a} aria-hidden style={{ "--a": `${a}deg` } as React.CSSProperties}
                      className="pointer-events-none absolute left-2.5 top-1 animate-burst text-[11px] text-warn">★</span>
                  ))}</Button>
                <Button size="icon" aria-label="Not helpful" title="Not helpful" onClick={() => { onFeedback(msg.feedbackMessageId!, "down"); setAskComment(true); }}
                  className={msg.feedbackRating === "down" ? "text-bad" : ""}><ThumbsDown size={14} /></Button>
              </>
            )}
            <Button size="icon" aria-label="Copy answer" title="Copy answer" onClick={copyAnswer}>{copied ? <Check size={14} className="text-ok" /> : <Copy size={14} />}</Button>
            {otherModel && msg.question && (
              <Button size="xs" title={`Ask the same question with ${otherModel.label}`} onClick={() => onRetry(msg.question!, otherModel.id)}>
                <RefreshCw size={13} /> Retry with {otherModel.id === "gemini" ? "Gemini" : "Local"}</Button>
            )}
            {(msg.sql || hasRows) && <Button size="xs" onClick={() => onInspect(msg)} title="Full results, SQL and timings"><PanelRight size={13} /> Details</Button>}
          </div>
        )}

        {askComment && msg.feedbackRating === "down" && (
          <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); onFeedback(msg.feedbackMessageId!, "down", comment); setAskComment(false); }}>
            <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={1000} autoFocus
              placeholder="What was wrong? (optional, helps improve answers)"
              className="h-8 flex-1 rounded-lg border border-line bg-surface-1 px-3 text-[13px] outline-none focus:border-accent/60" />
            <Button variant="outline" type="submit">Send</Button>
          </form>
        )}

        {!live && (msg.followUps?.length ?? 0) > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {msg.followUps!.map((f) => (
              <button key={f} type="button" onClick={() => onFollowUp(f)}
                className="rounded-lg border border-dashed border-line-strong bg-surface-1 px-3 py-1 text-left text-[13px] text-fg-muted transition hover:-rotate-1 hover:border-solid hover:bg-marker/30 hover:text-fg">
                {f}
              </button>
            ))}
          </div>
        )}
      </div>
    </article>
  );
}

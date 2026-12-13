"use client";
import { useMemo, useState } from "react";
import { Check, ChevronDown, Copy, Database, Sparkles, ShieldCheck, Wrench, Zap } from "lucide-react";
import { prettySql, tablesInSql, tokenize, tokenLines, type TokenKind } from "../../lib/sql";
import { Badge, Button, Spinner } from "../ui/Button";
import Markdown from "./Markdown";

const COLORS: Record<TokenKind, string> = {
  kw: "text-sql-kw font-medium", fn: "text-sql-fn", str: "text-sql-str", num: "text-sql-num",
  cmt: "text-sql-cmt italic", id: "text-sql-id", op: "text-fg-subtle", ws: "",
};

export default function SqlBlock({ sql, tables = [], repaired, cached, live, defaultOpen = true, onExplain }: {
  sql: string; tables?: string[]; repaired?: boolean; cached?: boolean; live?: boolean; defaultOpen?: boolean;
  onExplain?: () => Promise<string>;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [copied, setCopied] = useState(false);
  const [explanation, setExplanation] = useState<string | null>(null);
  const [explaining, setExplaining] = useState(false);
  const [explainError, setExplainError] = useState<string | null>(null);
  const pretty = useMemo(() => prettySql(sql), [sql]);
  const rows = useMemo(() => tokenLines(tokenize(pretty)), [pretty]);
  const lines = rows.length;
  // Show the tables the query really reads; fall back to the planner's list if none can be found.
  const used = useMemo(() => tablesInSql(sql), [sql]);
  const shownTables = used.length ? used : tables;

  async function copy() {
    await navigator.clipboard.writeText(pretty);
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  }

  async function explain() {
    if (!onExplain || explaining) return;
    setExplaining(true); setExplainError(null);
    try { setExplanation(await onExplain()); } catch (e) { setExplainError(e instanceof Error ? e.message : String(e)); }
    finally { setExplaining(false); }
  }

  return (
    <div className="animate-rise overflow-hidden rounded-xl border border-line bg-surface-1">
      <div className="flex items-center gap-2 border-b border-line/70 bg-surface-2/50 px-3 py-1.5">
        <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
          className="flex shrink-0 items-center gap-1.5 whitespace-nowrap font-mono text-[11.5px] font-medium uppercase tracking-wider text-fg-muted hover:text-fg">
          <ChevronDown size={13} className={`transition-transform ${open ? "" : "-rotate-90"}`} />
          SQL
          <span className="normal-case tracking-normal text-fg-subtle">· {lines} line{lines === 1 ? "" : "s"}</span>
        </button>
        <div className="ml-1 flex flex-wrap items-center gap-1">
          <Badge tone="ok" title="Checked: one read-only SELECT on approved tables and columns, with a row limit"><ShieldCheck size={11} /> read-only</Badge>
          {repaired && <Badge tone="warn" title="The first query failed a check and was repaired"><Wrench size={11} /> repaired</Badge>}
          {cached && <Badge tone="accent" title="Served from the validated query cache"><Zap size={11} /> cached</Badge>}
          {shownTables.slice(0, 5).map((t) => <Badge key={t}><Database size={10} /> {t}</Badge>)}
          {shownTables.length > 5 && <Badge title={shownTables.slice(5).join(", ")}>+{shownTables.length - 5}</Badge>}
        </div>
        <div className="ml-auto flex items-center gap-0.5">
          {onExplain && <Button size="xs" onClick={explain} disabled={explaining || live} title="Explain this query in plain English">
            {explaining ? <Spinner size={12} /> : <Sparkles size={13} />} Explain</Button>}
          <Button size="xs" onClick={copy} title="Copy SQL">{copied ? <Check size={13} className="text-ok" /> : <Copy size={13} />}{copied ? "Copied" : "Copy"}</Button>
        </div>
      </div>
      {open && (
        <pre className="max-h-[360px] overflow-auto py-2.5 font-mono text-[12.5px] leading-[1.65]">
          <code>
            {rows.map((line, i) => (
              <div key={i} className="flex">
                <span className="w-10 shrink-0 select-none pr-3 text-right text-fg-subtle/60">{i + 1}</span>
                <span className="whitespace-pre pr-4">
                  {line.map((t, j) => <span key={j} className={COLORS[t.kind]}>{t.text}</span>)}
                  {live && i === lines - 1 && <span className="ml-0.5 inline-block h-[1.1em] w-[7px] translate-y-[2px] animate-blink bg-accent" />}
                </span>
              </div>
            ))}
          </code>
        </pre>
      )}
      {(explanation || explainError) && (
        <div className="border-t border-line/70 bg-accent/5 px-4 py-2 text-[13px]">
          <p className="mb-1 flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-wider text-accent-fg"><Sparkles size={12} /> In plain English</p>
          {explanation ? <div className="prose-answer text-fg-muted"><Markdown text={explanation} /></div> : <p className="text-bad">{explainError}</p>}
        </div>
      )}
    </div>
  );
}

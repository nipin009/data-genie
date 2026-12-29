"use client";
import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { ChevronRight, KeyRound, Link2, MessageSquarePlus, Search, Table2 } from "lucide-react";
import type { DomainPayload, SchemaPayload } from "../../lib/types";
import { getDomain, getSchema } from "../../lib/api";
import { compact, label } from "../../lib/format";
import PageFrame from "../../components/shell/PageFrame";
import { Badge, Button, Spinner } from "../../components/ui/Button";
import UserTables from "../../components/data/UserTables";
import RefreshStatus from "../../components/data/RefreshStatus";

/** The main dataset (read-only, with its join keys) and the tables people create themselves. */
export default function DataPage() {
  const router = useRouter();
  const [schema, setSchema] = useState<SchemaPayload | null>(null);
  const [domain, setDomain] = useState<DomainPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [tab, setTab] = useState<"dataset" | "mine">("dataset");
  const [openTable, setOpenTable] = useState<string | null>(null);

  const loadSchema = () => getSchema().then(setSchema).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  useEffect(() => {
    void loadSchema();
    getDomain().then(setDomain).catch(() => setDomain(null));
  }, []);

  const tables = useMemo(() => {
    if (!schema) return [];
    const q = query.trim().toLowerCase();
    return Object.entries(schema.tables)
      .filter(([, t]) => !t.created)
      .filter(([name, t]) => !q || name.toLowerCase().includes(q) || t.columns.some((c) => c.toLowerCase().includes(q)))
      .sort((a, b) => (b[1].row_count ?? 0) - (a[1].row_count ?? 0));
  }, [schema, query]);

  function ask(table: string) {
    sessionStorage.setItem("dg.draft", `Using ${label(table).toLowerCase()}, `);
    router.push("/?new=1");
  }

  const main = Object.values(schema?.tables ?? {}).filter((t) => !t.created);
  const totalRows = main.reduce((a, t) => a + (t.row_count ?? 0), 0);

  return (
    <PageFrame title="Data" subtitle={domain?.summary || "Tables and columns the assistant is allowed to query."}
      actions={schema && tab === "dataset" && (
        <div className="flex gap-2 font-mono text-[11.5px] text-fg-muted">
          <Badge>{main.length} tables</Badge>
          <Badge>{compact(totalRows)} rows</Badge>
          <Badge>{schema.join_edges.length} joins</Badge>
        </div>
      )}>
      <div className="mb-5 flex gap-1.5" role="group" aria-label="Which tables">
        <Button variant={tab === "dataset" ? "solid" : "outline"} aria-pressed={tab === "dataset"} onClick={() => { setTab("dataset"); void loadSchema(); }}>Dataset</Button>
        <Button variant={tab === "mine" ? "solid" : "outline"} aria-pressed={tab === "mine"} onClick={() => setTab("mine")}>My tables</Button>
      </div>
      {tab === "mine" ? <UserTables onAsk={ask} /> : <>
      <RefreshStatus onUpdated={loadSchema} />
      <label className="mb-4 flex h-10 items-center gap-2 rounded-xl border border-line bg-surface-1 px-3 text-fg-subtle focus-within:border-accent/60">
        <Search size={15} />
        <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find a table or column (e.g. borough, inspection, permit)"
          className="w-full bg-transparent text-[13.5px] text-fg outline-none placeholder:text-fg-subtle" />
      </label>
      {error && <p className="rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-[13px] text-bad">{error}</p>}
      {!schema && !error && <p className="flex items-center gap-2 text-[13px] text-fg-subtle"><Spinner /> Loading schema…</p>}
      <div className="grid gap-2">
        {tables.map(([name, t]) => {
          const isOpen = openTable === name || (query.trim().length > 1 && tables.length <= 3);
          const fks = new Map<string, string>();
          for (const fk of t.foreign_keys) (fk.constrained_columns ?? []).forEach((c, i) => fks.set(c, `${fk.referred_table}.${fk.referred_columns?.[i] ?? ""}`));
          const q = query.trim().toLowerCase();
          return (
            <section key={name} className="rounded-xl border border-line bg-surface-1">
              <button type="button" onClick={() => setOpenTable(isOpen ? null : name)}
                className="flex w-full items-center gap-3 px-4 py-3 text-left">
                <ChevronRight size={15} className={`text-fg-subtle transition-transform ${isOpen ? "rotate-90" : ""}`} />
                <Table2 size={15} className="text-accent-fg" />
                <span className="font-mono text-[13.5px] font-medium text-fg">{name}</span>
                <span className="text-[12px] text-fg-subtle">{t.columns.length} columns</span>
                <span className="ml-auto font-mono text-[12px] text-fg-muted">{t.row_count != null ? `${compact(t.row_count)} rows` : ""}</span>
              </button>
              {isOpen && (
                <div className="border-t border-line/70 px-4 pb-4 pt-3">
                  <div className="flex flex-wrap gap-1.5">
                    {t.columns.map((c) => (
                      <span key={c} title={fks.get(c) ? `joins ${fks.get(c)}` : undefined}
                        className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-mono text-[11.5px] ${
                          q && c.toLowerCase().includes(q) ? "border-accent/50 bg-accent/10 text-accent-fg" : "border-line text-fg-muted"}`}>
                        {t.primary_keys.includes(c) && <KeyRound size={10} className="text-warn" />}
                        {fks.has(c) && <Link2 size={10} className="text-sql-fn" />}
                        {c}
                      </span>
                    ))}
                  </div>
                  <Button variant="outline" className="mt-3" onClick={() => ask(name)}><MessageSquarePlus size={13} /> Ask about {label(name).toLowerCase()}</Button>
                </div>
              )}
            </section>
          );
        })}
      </div>
      </>}
    </PageFrame>
  );
}

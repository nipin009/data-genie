"use client";
import { useEffect, useState } from "react";
import { ChevronRight, Plus, Table2 } from "lucide-react";
import type { UserTable } from "../../lib/types";
import { listUserTables } from "../../lib/api";
import { Button, Spinner } from "../ui/Button";
import { ErrorNote } from "../ui/Dialog";
import CreateTable from "./CreateTable";
import TableEditor from "./TableEditor";

/** Tables people make here. They are kept apart from the main dataset, which stays read-only. */
export default function UserTables({ onAsk }: { onAsk: (table: string) => void }) {
  const [tables, setTables] = useState<UserTable[] | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [openName, setOpenName] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listUserTables().then((r) => { setTables(r.tables); setEnabled(r.enabled); })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  if (error) return <ErrorNote>{error}</ErrorNote>;
  if (!tables) return <p className="flex items-center gap-2 text-[13px] text-fg-subtle"><Spinner /> Loading your tables…</p>;
  if (!enabled) return <p className="text-[13.5px] text-fg-muted">Creating tables is switched off on this server.</p>;

  const current = tables.find((t) => t.name === openName);
  if (current) {
    return (
      <TableEditor key="editor" table={current} onBack={() => setOpenName(null)} onAsk={() => onAsk(current.name)}
        onChanged={(next) => {
          setTables(next ? tables.map((t) => (t.name === current.name ? next : t)) : tables.filter((t) => t.name !== current.name));
          setOpenName(next?.name ?? null);
        }} />
    );
  }
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <p className="min-w-0 flex-1 text-[13.5px] text-fg-muted">Add your own data and ask about it in chat, on its own or together with the main dataset.</p>
        <Button variant="solid" onClick={() => setCreating(true)}><Plus size={14} /> New table</Button>
      </div>
      {!tables.length && (
        <div className="rounded-lg border border-dashed border-line-strong px-4 py-10 text-center">
          <p className="font-hand text-[19px] font-semibold text-fg">No tables yet</p>
          <p className="mt-1 text-[13.5px] text-fg-muted">Define columns and type rows in, or import a CSV.</p>
        </div>
      )}
      <div className="grid gap-2">
        {tables.map((t) => (
          <button key={t.name} type="button" onClick={() => setOpenName(t.name)}
            className="flex w-full items-center gap-3 rounded-xl border border-line bg-surface-1 px-4 py-3 text-left hover:border-line-strong">
            <Table2 size={15} className="shrink-0 text-accent-fg" />
            <span className="min-w-0 flex-1">
              <span className="block truncate font-mono text-[13.5px] font-medium text-fg">{t.name}</span>
              {t.description && <span className="block truncate text-[12.5px] text-fg-subtle">{t.description}</span>}
            </span>
            <span className="hidden text-[12px] text-fg-subtle sm:inline">{t.columns.length} columns</span>
            <span className="font-mono text-[12px] text-fg-muted">{t.row_count.toLocaleString("en-US")} {t.row_count === 1 ? "row" : "rows"}</span>
            <ChevronRight size={15} className="text-fg-subtle" />
          </button>
        ))}
      </div>
      {creating && <CreateTable onClose={() => setCreating(false)} onCreated={(t) => { setTables([...tables, t]); setOpenName(t.name); }} />}
    </>
  );
}

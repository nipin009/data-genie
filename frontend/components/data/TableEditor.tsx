"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import * as Menu from "@radix-ui/react-dropdown-menu";
import { ArrowDown, ArrowLeft, ArrowUp, ChevronDown, Eraser, FileUp, MessageSquarePlus, Pencil, Plus, Trash2 } from "lucide-react";
import type { ColumnType, Row, UserTable } from "../../lib/types";
import {
  addUserRows, alterUserTable, deleteUserRows, dropUserTable, getUserRows, truncateUserTable, updateUserRow,
} from "../../lib/api";
import { Badge, Button, Spinner } from "../ui/Button";
import { asName, ErrorNote, fieldClass, FormDialog } from "../ui/Dialog";
import { CsvPicker, TypeSelect } from "./CreateTable";

const PAGE = 50;
const menuItem = "flex cursor-pointer select-none items-center gap-2 rounded-md px-2 py-1.5 text-[13px] text-fg outline-none data-[highlighted]:bg-surface-2";
const cellInput = "h-8 w-full min-w-[7rem] rounded-md border border-accent bg-ink px-2 text-[13px] text-fg outline-none";

type Open = { kind: "rename" | "describe" | "add_column" | "csv" | "truncate" | "drop" | "delete_rows" }
  | { kind: "rename_column" | "drop_column"; column: string };

const shown = (v: unknown) => (v === null || v === undefined ? "" : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));

function CellInput({ type, value, onChange, label, ...rest }: {
  type: ColumnType; value: string; onChange: (v: string) => void; label: string;
} & Omit<React.InputHTMLAttributes<HTMLInputElement>, "type" | "value" | "onChange">) {
  if (type === "boolean") {
    return (
      <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className={cellInput}
        autoFocus={rest.autoFocus} onKeyDown={rest.onKeyDown as never} onBlur={rest.onBlur as never}>
        <option value="">empty</option><option value="yes">yes</option><option value="no">no</option>
      </select>
    );
  }
  return <input {...rest} aria-label={label} type={type === "date" ? "date" : "text"} value={value}
    inputMode={type === "integer" ? "numeric" : type === "decimal" ? "decimal" : undefined}
    onChange={(e) => onChange(e.target.value)} className={cellInput} />;
}

/** One created table: rows as an editable grid, plus its structure and removal actions. */
export default function TableEditor({ table, onBack, onChanged, onAsk }: {
  table: UserTable; onBack: () => void; onChanged: (next: UserTable | null) => void; onAsk: () => void;
}) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [total, setTotal] = useState(table.row_count);
  const [offset, setOffset] = useState(0);
  const [sort, setSort] = useState({ by: "id", desc: false });
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [editing, setEditing] = useState<{ id: number; column: string; value: string } | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState<Open | null>(null);
  const [text, setText] = useState("");
  const [kind, setKind] = useState<ColumnType>("text");
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const request = useRef(0);
  const saving = useRef(false);
  const firstNew = useRef<HTMLTableRowElement>(null);
  const edit = table.can_edit;

  const load = useCallback(async () => {
    const mine = ++request.current;
    try {
      const page = await getUserRows(table.name, { limit: PAGE, offset, sort: sort.by, desc: sort.desc });
      if (mine !== request.current) return; // a newer page was asked for meanwhile
      if (!page.rows.length && offset > 0 && page.total > 0) { setOffset(Math.floor((page.total - 1) / PAGE) * PAGE); return; }
      setRows(page.rows);
      setTotal(page.total);
      setSelected(new Set());
    } catch (e) { if (mine === request.current) setError(e instanceof Error ? e.message : String(e)); }
  }, [table.name, offset, sort]);
  useEffect(() => { void load(); }, [load]);

  const rowsChanged = async (delta: number) => { onChanged({ ...table, row_count: total + delta }); await load(); };
  const show = (next: Open, value = "") => { setText(value); setKind("text"); setFile(null); setError(null); setOpen(next); };

  async function saveCell() {
    if (!editing || saving.current) return;
    const { id, column, value } = editing;
    const before = rows?.find((r) => r.id === id);
    if (before && shown(before[column]) === value) { setEditing(null); return; }
    saving.current = true;
    try {
      const { row } = await updateUserRow(table.name, id, { [column]: value === "" ? null : value });
      setRows((all) => all?.map((r) => (r.id === id ? row : r)) ?? null);
      setEditing(null);
      setError(null);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { saving.current = false; }
  }

  async function addRow() {
    if (adding) return;
    setAdding(true);
    try {
      await addUserRows(table.name, { rows: [Object.fromEntries(table.columns.map((c) => [c.name, draft[c.name] || null]))] });
      setDraft({});
      setError(null);
      await rowsChanged(1);
      firstNew.current?.querySelector<HTMLElement>("input,select")?.focus();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setAdding(false); }
  }

  const close = () => setOpen(null);
  const ids = (rows ?? []).map((r) => r.id as number);
  const alter = async (body: Parameters<typeof alterUserTable>[1]) => onChanged(await alterUserTable(table.name, body));

  return (
    <section>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Button size="icon" aria-label="Back to all tables" onClick={onBack}><ArrowLeft size={16} /></Button>
        <div className="min-w-0 flex-1">
          <h2 className="break-all font-mono text-[16px] font-semibold text-fg">{table.name}</h2>
          <p className="text-[12.5px] text-fg-subtle">{table.description || "No description"} · {total.toLocaleString("en-US")} {total === 1 ? "row" : "rows"}</p>
        </div>
        <Button variant="outline" onClick={onAsk}><MessageSquarePlus size={13} /> Ask about it</Button>
        {edit && (
          <>
            <Button variant="outline" onClick={() => show({ kind: "add_column" })}><Plus size={13} /> Column</Button>
            <Button variant="outline" onClick={() => show({ kind: "csv" })}><FileUp size={13} /> Import CSV</Button>
            <Menu.Root modal={false}>
              <Menu.Trigger asChild><Button variant="outline">Table <ChevronDown size={13} /></Button></Menu.Trigger>
              <Menu.Portal>
                <Menu.Content align="end" sideOffset={4} className="z-50 min-w-[190px] rounded-lg border border-line-strong bg-surface-1 p-1 shadow-sketch">
                  <Menu.Item className={menuItem} onSelect={() => show({ kind: "rename" }, table.name)}><Pencil size={13} /> Rename</Menu.Item>
                  <Menu.Item className={menuItem} onSelect={() => show({ kind: "describe" }, table.description)}><Pencil size={13} /> Edit description</Menu.Item>
                  <Menu.Separator className="my-1 border-t border-line" />
                  <Menu.Item className={`${menuItem} !text-bad`} onSelect={() => show({ kind: "truncate" })}><Eraser size={13} /> Empty table (truncate)</Menu.Item>
                  <Menu.Item className={`${menuItem} !text-bad`} onSelect={() => show({ kind: "drop" })}><Trash2 size={13} /> Delete table</Menu.Item>
                </Menu.Content>
              </Menu.Portal>
            </Menu.Root>
          </>
        )}
      </div>
      {!edit && <p className="mb-3 text-[12.5px] text-fg-subtle">Only the person who made this table can change it.</p>}
      {table.hidden_in_chat.length > 0 && (
        <p className="mb-3 text-[12.5px] text-warn">Looks like personal data, so chat never reads: {table.hidden_in_chat.join(", ")}.</p>
      )}
      {error && <div className="mb-3"><ErrorNote>{error}</ErrorNote></div>}

      <div className="overflow-x-auto rounded-lg border border-line bg-surface-1">
        <table className="w-full border-collapse text-[13px]">
          <thead>
            <tr className="border-b border-line-strong text-left">
              {edit && (
                <th className="w-9 px-3 py-2">
                  <input type="checkbox" aria-label="Select all rows on this page" checked={ids.length > 0 && selected.size === ids.length}
                    onChange={(e) => setSelected(e.target.checked ? new Set(ids) : new Set())} className="accent-[rgb(var(--accent))]" />
                </th>
              )}
              {[{ name: "id", type: "integer" }, ...table.columns].map((c) => (
                <th key={c.name} className="whitespace-nowrap px-2 py-1.5 font-normal" aria-sort={sort.by === c.name ? (sort.desc ? "descending" : "ascending") : undefined}>
                  <span className="inline-flex items-center gap-0.5">
                    <button type="button" title="Sort" onClick={() => { setOffset(0); setSort({ by: c.name, desc: sort.by === c.name && !sort.desc }); }}
                      className="inline-flex items-center gap-1 rounded px-1 font-mono text-[12.5px] font-semibold text-fg hover:bg-surface-2">
                      {c.name} {sort.by === c.name && (sort.desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />)}
                    </button>
                    {edit && c.name !== "id" && (
                      <Menu.Root modal={false}>
                        <Menu.Trigger asChild>
                          <button type="button" aria-label={`Change column ${c.name}`} className="rounded p-0.5 text-fg-subtle hover:bg-surface-2 hover:text-fg"><ChevronDown size={12} /></button>
                        </Menu.Trigger>
                        <Menu.Portal>
                          <Menu.Content align="start" sideOffset={4} className="z-50 min-w-[160px] rounded-lg border border-line-strong bg-surface-1 p-1 shadow-sketch">
                            <Menu.Item className={menuItem} onSelect={() => show({ kind: "rename_column", column: c.name }, c.name)}><Pencil size={13} /> Rename column</Menu.Item>
                            <Menu.Item className={`${menuItem} !text-bad`} disabled={table.columns.length === 1}
                              onSelect={() => show({ kind: "drop_column", column: c.name })}><Trash2 size={13} /> Delete column</Menu.Item>
                          </Menu.Content>
                        </Menu.Portal>
                      </Menu.Root>
                    )}
                  </span>
                  <span className="block px-1 text-[11px] text-fg-subtle">{c.name === "id" ? "automatic" : c.type}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(rows ?? []).map((r) => {
              const id = r.id as number;
              return (
                <tr key={id} className={`border-b border-line/50 ${selected.has(id) ? "bg-accent/10" : "hover:bg-surface-2/50"}`}>
                  {edit && (
                    <td className="px-3">
                      <input type="checkbox" aria-label={`Select row ${id}`} checked={selected.has(id)} className="accent-[rgb(var(--accent))]"
                        onChange={(e) => { const next = new Set(selected); if (e.target.checked) next.add(id); else next.delete(id); setSelected(next); }} />
                    </td>
                  )}
                  <td className="px-3 font-mono text-[12px] text-fg-subtle">{id}</td>
                  {table.columns.map((c) => {
                    const active = editing?.id === id && editing.column === c.name;
                    return (
                      <td key={c.name} className="p-1">
                        {active ? (
                          <CellInput autoFocus type={c.type} label={`${c.name}, row ${id}`} value={editing.value}
                            onChange={(value) => setEditing({ ...editing, value })} onBlur={() => void saveCell()}
                            onKeyDown={(e) => { if (e.key === "Enter") void saveCell(); if (e.key === "Escape") { setEditing(null); setError(null); } }} />
                        ) : (
                          <button type="button" disabled={!edit} title={edit ? "Click to edit" : undefined}
                            onClick={() => setEditing({ id, column: c.name, value: shown(r[c.name]) })}
                            className={`block h-8 w-full max-w-[22rem] truncate rounded-md px-2 text-left ${edit ? "hover:bg-surface-3/60" : ""} ${c.type === "integer" || c.type === "decimal" ? "font-mono tabular" : ""}`}>
                            {shown(r[c.name]) || <span className="text-fg-subtle">empty</span>}
                          </button>
                        )}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
            {edit && (
              <tr ref={firstNew} className="bg-surface-2/40" onKeyDown={(e) => { if (e.key === "Enter" && !(e.target instanceof HTMLButtonElement)) void addRow(); }}>
                <td colSpan={2} className="px-2 py-1.5">
                  <Button size="xs" variant="solid" disabled={adding || !Object.values(draft).some(Boolean)} onClick={() => void addRow()}><Plus size={12} /> Add row</Button>
                </td>
                {table.columns.map((c) => (
                  <td key={c.name} className="p-1">
                    <CellInput type={c.type} label={`New ${c.name}`} value={draft[c.name] ?? ""} placeholder={c.name}
                      onChange={(value) => setDraft({ ...draft, [c.name]: value })} />
                  </td>
                ))}
              </tr>
            )}
          </tbody>
        </table>
        {rows === null && !error && <p className="flex items-center gap-2 p-4 text-[13px] text-fg-subtle"><Spinner /> Loading rows…</p>}
        {rows?.length === 0 && <p className="p-4 text-[13px] text-fg-subtle">{edit ? "No rows yet. Type values in the line above, or import a CSV." : "No rows yet."}</p>}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2 text-[12.5px] text-fg-muted">
        {selected.size > 0 && (
          <Button variant="outline" className="!text-bad" onClick={() => show({ kind: "delete_rows" })}><Trash2 size={13} /> Delete {selected.size} selected</Button>
        )}
        {total > PAGE && (
          <span className="ml-auto inline-flex items-center gap-2">
            {offset + 1}–{Math.min(offset + PAGE, total)} of {total.toLocaleString("en-US")}
            <Button size="xs" variant="outline" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button>
            <Button size="xs" variant="outline" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</Button>
          </span>
        )}
      </div>

      {open?.kind === "rename" && (
        <FormDialog title="Rename table" submit="Rename" disabled={!text.trim() || text === table.name} onClose={close} action={() => alter({ action: "rename", new_name: text.trim() })}>
          <input autoFocus aria-label="New table name" value={text} maxLength={48} onChange={(e) => setText(asName(e.target.value))} className={fieldClass} />
        </FormDialog>
      )}
      {open?.kind === "describe" && (
        <FormDialog title="Edit description" submit="Save" onClose={close} action={() => alter({ action: "describe", description: text.trim() })}>
          <input autoFocus aria-label="Description" value={text} maxLength={200} onChange={(e) => setText(e.target.value)} className={fieldClass} />
        </FormDialog>
      )}
      {open?.kind === "add_column" && (
        <FormDialog title="Add a column" submit="Add column" disabled={!text.trim()} onClose={close}
          action={async () => { await alter({ action: "add_column", column: text.trim(), type: kind }); await load(); }}>
          <div className="flex gap-2">
            <input autoFocus aria-label="Column name" value={text} maxLength={48} onChange={(e) => setText(asName(e.target.value))} placeholder="column name" className={fieldClass} />
            <TypeSelect label="Column type" value={kind} onChange={setKind} />
          </div>
        </FormDialog>
      )}
      {open?.kind === "rename_column" && (
        <FormDialog title={`Rename ${open.column}`} submit="Rename" disabled={!text.trim() || text === open.column} onClose={close}
          action={async () => {
            await alter({ action: "rename_column", column: open.column, new_name: text.trim() });
            if (sort.by === open.column) setSort({ by: "id", desc: false }); else await load();
          }}>
          <input autoFocus aria-label="New column name" value={text} maxLength={48} onChange={(e) => setText(asName(e.target.value))} className={fieldClass} />
        </FormDialog>
      )}
      {open?.kind === "drop_column" && (
        <FormDialog danger title={`Delete column ${open.column}?`} submit="Delete column" onClose={close}
          action={async () => {
            await alter({ action: "drop_column", column: open.column });
            if (sort.by === open.column) setSort({ by: "id", desc: false }); else await load();
          }}>
          <p className="text-[13.5px] text-fg-muted">Its values in all {total.toLocaleString("en-US")} rows are lost. This cannot be undone.</p>
        </FormDialog>
      )}
      {open?.kind === "csv" && (
        <FormDialog title="Import rows from CSV" submit="Import" disabled={!file} onClose={close}
          action={async () => { const { added } = await addUserRows(table.name, { csv: await file!.text() }); await rowsChanged(added); }}>
          <CsvPicker file={file} onPick={setFile} />
          <p className="text-[12px] text-fg-subtle">Rows are added to the ones already here. Column names must match: {table.columns.map((c) => c.name).join(", ")}.</p>
        </FormDialog>
      )}
      {open?.kind === "delete_rows" && (
        <FormDialog danger title={`Delete ${selected.size} ${selected.size === 1 ? "row" : "rows"}?`} submit="Delete" onClose={close}
          action={async () => { const { deleted } = await deleteUserRows(table.name, Array.from(selected)); await rowsChanged(-deleted); }}>
          <p className="text-[13.5px] text-fg-muted">This cannot be undone.</p>
        </FormDialog>
      )}
      {(open?.kind === "truncate" || open?.kind === "drop") && (
        <FormDialog danger title={open.kind === "drop" ? "Delete this table?" : "Empty this table?"} disabled={text !== table.name} onClose={close}
          submit={open.kind === "drop" ? "Delete table" : "Delete all rows"}
          action={async () => {
            if (open.kind === "drop") { await dropUserTable(table.name, text); onChanged(null); return; }
            await truncateUserTable(table.name, text);
            onChanged({ ...table, row_count: 0 });
            if (offset) setOffset(0); else await load();
          }}>
          <p className="text-[13.5px] text-fg-muted">
            {open.kind === "drop" ? "The table and all its data" : "All rows"} ({total.toLocaleString("en-US")} now) are removed for good{open.kind === "drop" ? "." : "; the columns stay."}
          </p>
          <label className="grid gap-1 text-[12.5px] text-fg-muted"><span>Type <Badge>{table.name}</Badge> to confirm</span>
            <input autoFocus value={text} onChange={(e) => setText(e.target.value)} autoComplete="off" className={`${fieldClass} font-mono`} />
          </label>
        </FormDialog>
      )}
    </section>
  );
}

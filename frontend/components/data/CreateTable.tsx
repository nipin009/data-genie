"use client";
import { useState } from "react";
import { FileUp, Plus, Trash2 } from "lucide-react";
import type { ColumnType, UserTable } from "../../lib/types";
import { createUserTable } from "../../lib/api";
import { Button } from "../ui/Button";
import { asName, fieldClass, FormDialog } from "../ui/Dialog";

export const COLUMN_TYPES: Array<{ value: ColumnType; label: string }> = [
  { value: "text", label: "Text" }, { value: "integer", label: "Whole number" }, { value: "decimal", label: "Decimal" },
  { value: "date", label: "Date" }, { value: "boolean", label: "Yes / no" },
];

export function TypeSelect({ value, onChange, label }: { value: ColumnType; onChange: (t: ColumnType) => void; label: string }) {
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value as ColumnType)} className={`${fieldClass} !w-36 shrink-0`}>
      {COLUMN_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
    </select>
  );
}

export function CsvPicker({ file, onPick }: { file: File | null; onPick: (f: File | null) => void }) {
  return (
    <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-dashed border-line-strong px-3 py-4 text-[13.5px] text-fg-muted focus-within:border-accent hover:bg-surface-2">
      <FileUp size={16} /> {file ? file.name : "Choose a CSV file (first row = column names)"}
      <input type="file" accept=".csv,text/csv" className="sr-only" onChange={(e) => onPick(e.target.files?.[0] ?? null)} />
    </label>
  );
}

/** New table, either from a list of columns or straight from a CSV file. */
export default function CreateTable({ onClose, onCreated }: { onClose: () => void; onCreated: (t: UserTable) => void }) {
  const [mode, setMode] = useState<"columns" | "csv">("columns");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [columns, setColumns] = useState<Array<{ name: string; type: ColumnType }>>([{ name: "", type: "text" }, { name: "", type: "integer" }]);
  const [file, setFile] = useState<File | null>(null);
  const filled = columns.filter((c) => c.name.trim());
  const set = (i: number, patch: Partial<{ name: string; type: ColumnType }>) =>
    setColumns(columns.map((c, j) => (j === i ? { ...c, ...patch } : c)));

  return (
    <FormDialog wide title="New table" submit="Create table" onClose={onClose}
      disabled={!name.trim() || (mode === "csv" ? !file : !filled.length)}
      action={async () => onCreated(await createUserTable({
        name: name.trim(), description: description.trim(),
        ...(mode === "csv" && file ? { csv: await file.text() } : { columns: filled.map((c) => ({ ...c, name: c.name.trim() })) }),
      }))}>
      <div className="flex gap-1.5" role="group" aria-label="How to create it">
        <Button variant={mode === "columns" ? "solid" : "outline"} aria-pressed={mode === "columns"} onClick={() => setMode("columns")}>Define columns</Button>
        <Button variant={mode === "csv" ? "solid" : "outline"} aria-pressed={mode === "csv"} onClick={() => setMode("csv")}>Import a CSV</Button>
      </div>
      <label className="grid gap-1 text-[12.5px] text-fg-muted">Table name
        <input autoFocus value={name} onChange={(e) => setName(asName(e.target.value))} maxLength={48} placeholder="borough_targets" className={fieldClass} />
      </label>
      <label className="grid gap-1 text-[12.5px] text-fg-muted">What it holds (helps the assistant use it)
        <input value={description} onChange={(e) => setDescription(e.target.value)} maxLength={200} placeholder="Yearly crash target for each borough" className={fieldClass} />
      </label>
      {mode === "csv" ? (
        <><CsvPicker file={file} onPick={setFile} /><p className="text-[12px] text-fg-subtle">Column types are worked out from the values. Up to 10,000 rows per file.</p></>
      ) : (
        <div className="grid gap-2">
          <p className="text-[12.5px] text-fg-muted">Columns</p>
          {columns.map((c, i) => (
            <div key={i} className="flex gap-2">
              <input aria-label={`Column ${i + 1} name`} value={c.name} maxLength={48} onChange={(e) => set(i, { name: asName(e.target.value) })}
                placeholder={i === 0 ? "borough" : "column name"} className={fieldClass} />
              <TypeSelect label={`Column ${i + 1} type`} value={c.type} onChange={(type) => set(i, { type })} />
              <Button size="icon" className="mt-0.5" aria-label={`Remove column ${i + 1}`} disabled={columns.length === 1}
                onClick={() => setColumns(columns.filter((_, j) => j !== i))}><Trash2 size={14} /></Button>
            </div>
          ))}
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="outline" onClick={() => setColumns([...columns, { name: "", type: "text" }])}><Plus size={13} /> Add column</Button>
            <p className="text-[12px] text-fg-subtle">An <code className="font-mono">id</code> column is added for you. A column called borough, zip_code, agency or date joins to the city data.</p>
          </div>
        </div>
      )}
    </FormDialog>
  );
}

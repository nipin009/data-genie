"use client";
import { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight } from "lucide-react";
import type { Row } from "../../lib/types";
import { formatValue, isNumber, label } from "../../lib/format";

/** Sortable, paged result grid. Numbers are right-aligned in a monospace face. */
export default function ResultTable({ columns, rows, pageSize = 10 }: { columns: string[]; rows: Row[]; pageSize?: number }) {
  const [sort, setSort] = useState<{ col: string; dir: 1 | -1 } | null>(null);
  const [page, setPage] = useState(0);
  const numeric = useMemo(() => new Set(columns.filter((c) => rows.some((r) => isNumber(r[c])))), [columns, rows]);
  const sorted = useMemo(() => {
    if (!sort) return rows;
    return [...rows].sort((a, b) => {
      const x = a[sort.col], y = b[sort.col];
      if (x === y) return 0;
      if (x === null || x === undefined) return 1;
      if (y === null || y === undefined) return -1;
      return (isNumber(x) && isNumber(y) ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true })) * sort.dir;
    });
  }, [rows, sort]);
  const pages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const shown = sorted.slice(page * pageSize, page * pageSize + pageSize);

  function toggle(col: string) {
    setPage(0);
    setSort((s) => (!s || s.col !== col ? { col, dir: numeric.has(col) ? -1 : 1 } : s.dir === -1 ? { col, dir: 1 } : null));
  }

  return (
    <div>
      <div className="overflow-x-auto rounded-lg border border-line">
        <table className="w-full border-collapse text-[12.5px]">
          <thead className="bg-surface-2/70">
            <tr>
              {columns.map((c) => (
                <th key={c} className={`whitespace-nowrap border-b border-line px-3 py-2 font-medium text-fg-muted ${numeric.has(c) ? "text-right" : "text-left"}`}>
                  <button type="button" onClick={() => toggle(c)} title={c}
                    className={`inline-flex items-center gap-1 hover:text-fg ${numeric.has(c) ? "flex-row-reverse" : ""}`}>
                    {label(c)}
                    {sort?.col === c && (sort.dir === 1 ? <ArrowUp size={11} /> : <ArrowDown size={11} />)}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i} className="border-b border-line/50 last:border-0 hover:bg-surface-2/40">
                {columns.map((c) => (
                  <td key={c} className={`whitespace-nowrap px-3 py-1.5 ${numeric.has(c) ? "text-right font-mono tabular text-fg" : "text-fg-muted"}`}>
                    {formatValue(r[c], c)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="mt-2 flex items-center justify-end gap-2 font-mono text-[11px] text-fg-subtle">
          <span>{page * pageSize + 1}–{Math.min(sorted.length, (page + 1) * pageSize)} of {sorted.length}</span>
          <button type="button" aria-label="Previous page" disabled={page === 0} onClick={() => setPage((p) => p - 1)}
            className="rounded p-1 hover:bg-surface-2 disabled:opacity-30"><ChevronLeft size={14} /></button>
          <button type="button" aria-label="Next page" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)}
            className="rounded p-1 hover:bg-surface-2 disabled:opacity-30"><ChevronRight size={14} /></button>
        </div>
      )}
    </div>
  );
}

import type { Row } from "../../lib/types";
import { formatValue, isNumber, label } from "../../lib/format";

/** A single-row result as headline numbers. */
export default function KpiTiles({ columns, row }: { columns: string[]; row: Row }) {
  const measures = columns.filter((c) => isNumber(row[c]));
  const context = columns.filter((c) => !isNumber(row[c]));
  return (
    <div className="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
      {measures.map((c) => (
        <div key={c} className="rounded-xl border border-line-strong bg-surface-1 px-5 py-4 shadow-sketch">
          <p className="text-[13.5px] text-fg-muted">{label(c)}</p>
          <p className="relative isolate mt-1 inline-block px-1 font-mono text-[24px] font-semibold tabular tracking-tight text-fg">
            <span aria-hidden className="absolute inset-x-0 bottom-0.5 -z-10 h-[45%] origin-left animate-swipe rounded-md bg-marker/60" />
            {formatValue(row[c], c)}
          </p>
          {context.length > 0 && <p className="mt-0.5 truncate text-[11.5px] text-fg-subtle">{context.map((k) => `${label(k)}: ${formatValue(row[k], k)}`).join(" · ")}</p>}
        </div>
      ))}
    </div>
  );
}

"use client";
import { useMemo, useRef, useState } from "react";
import { AreaChart as AreaIcon, BarChart3, Download, Eraser, Image as ImageIcon, Info, LineChart as LineIcon, PieChart as PieIcon, Table2, X, ZoomIn } from "lucide-react";
import type { ChartSpec, Row } from "../../lib/types";
import { chartChoices, chartData } from "../../lib/chart";
import { download, slug, toCsv } from "../../lib/format";
import { chartToPng } from "../../lib/exportChart";
import ChartPanel from "./ChartPanel";
import ResultTable from "./ResultTable";
import KpiTiles from "./KpiTiles";
import { Button } from "../ui/Button";

type Kind = "bar" | "line" | "area" | "pie";
const ICONS = { bar: BarChart3, line: LineIcon, area: AreaIcon, pie: PieIcon } as const;

/** Chart / table switcher for one result, with CSV and PNG export. */
export default function ResultView({ columns, rows, chart, truncated, rowCount, question, onDraft }: {
  columns: string[]; rows: Row[]; chart?: ChartSpec; truncated?: boolean; rowCount?: number; question?: string;
  onDraft?: (text: string) => void;
}) {
  const spec: ChartSpec = chart ?? { type: "table" };
  const choices = useMemo(() => chartChoices(spec, columns, rows), [spec, columns, rows]);
  const suggested: Kind | null = ["bar", "line", "area", "pie"].includes(spec.type) && choices.includes(spec.type as Kind)
    ? (spec.type as Kind) : null;
  const [kind, setKind] = useState<Kind | null>(suggested);
  const [view, setView] = useState<"chart" | "table">(suggested ? "chart" : "table");
  const shaped = useMemo(() => chartData(spec, columns, rows), [spec, columns, rows]);
  const chartRef = useRef<HTMLDivElement>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const isKpi = rows.length === 1 && (spec.type === "kpi" || spec.type === "table");
  const name = slug(question || "result");

  if (isKpi) {
    return (
      <div className="animate-rise space-y-2">
        <KpiTiles columns={columns} row={rows[0]} />
      </div>
    );
  }
  const activeKind = kind ?? choices[0] ?? null;

  return (
    <div className="animate-rise rounded-xl border border-line bg-surface-1">
      <div className="flex flex-wrap items-center gap-1 border-b border-line/70 px-2 py-1.5">
        <div className="flex rounded-lg bg-surface-2 p-0.5">
          {choices.length > 0 && (
            <button type="button" onClick={() => setView("chart")}
              className={`flex h-6 items-center gap-1 rounded-md px-2 text-[12px] ${view === "chart" ? "bg-surface-1 text-fg shadow-sm" : "text-fg-subtle hover:text-fg"}`}>
              <BarChart3 size={12} /> Chart</button>
          )}
          <button type="button" onClick={() => setView("table")}
            className={`flex h-6 items-center gap-1 rounded-md px-2 text-[12px] ${view === "table" ? "bg-surface-1 text-fg shadow-sm" : "text-fg-subtle hover:text-fg"}`}>
            <Table2 size={12} /> Table</button>
        </div>
        {view === "chart" && choices.length > 0 && (
          <div className="ml-1 flex items-center gap-0.5">
            {choices.map((c) => {
              const Icon = ICONS[c];
              return (
                <button key={c} type="button" aria-label={`${c} chart`} title={`${c} chart`} onClick={() => setKind(c)}
                  className={`rounded-md p-1.5 ${activeKind === c ? "bg-accent/15 text-accent-fg" : "text-fg-subtle hover:bg-surface-2 hover:text-fg"}`}>
                  <Icon size={14} />
                </button>
              );
            })}
          </div>
        )}
        {spec.reason && view === "chart" && (
          <span className="ml-1 hidden items-center gap-1 text-[11.5px] text-fg-subtle md:flex" title="Why this chart was chosen">
            <Info size={12} /> {spec.reason}
          </span>
        )}
        <div className="ml-auto flex items-center gap-0.5">
          <span className="mr-1 font-mono text-[11px] text-fg-subtle">{(rowCount ?? rows.length).toLocaleString()} row{(rowCount ?? rows.length) === 1 ? "" : "s"}{truncated ? " · truncated" : ""}</span>
          {view === "chart" && activeKind && (
            <Button size="xs" title="Download chart as PNG" onClick={() => {
              setExportError(null);
              if (chartRef.current) chartToPng(chartRef.current, `${name}.png`).catch((e) => setExportError(String(e)));
            }}><ImageIcon size={13} /> PNG</Button>
          )}
          <Button size="xs" title="Download results as CSV" onClick={() => download(`${name}.csv`, toCsv(columns, rows), "text/csv")}>
            <Download size={13} /> CSV</Button>
        </div>
      </div>
      <div className="p-3">
        {view === "chart" && activeKind && shaped
          ? <ChartPanel ref={chartRef} kind={activeKind} shaped={shaped} series={Boolean(spec.series)}
              onPick={onDraft ? setPicked : undefined} />
          : <ResultTable columns={columns} rows={rows} />}
        {view === "chart" && activeKind && onDraft && (picked ? (
          <div key={picked} className="mt-2 flex animate-rise flex-wrap items-center gap-2 text-[13px]">
            <span className="bg-marker/40 px-1.5 font-semibold text-fg">{picked}</span>
            <Button size="xs" variant="outline" onClick={() => onDraft(`Only for ${picked}`)}><ZoomIn size={13} /> Zoom in</Button>
            <Button size="xs" variant="outline" onClick={() => onDraft(`Leave out ${picked}`)}><Eraser size={13} /> Leave it out</Button>
            <Button size="xs" onClick={() => setPicked(null)} aria-label="Clear selection"><X size={13} /></Button>
          </div>
        ) : <p className="mt-1 text-[12.5px] text-fg-subtle">Click the chart to dig into one part of it.</p>)}
        {truncated && <p className="mt-2 text-[11.5px] text-warn">Only the first {rows.length} rows are shown: the result was capped at the row limit.</p>}
        {exportError && <p className="mt-2 text-[11.5px] text-bad">{exportError}</p>}
      </div>
    </div>
  );
}

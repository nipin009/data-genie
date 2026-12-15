import type { ChartSpec, Row } from "./types";
import { isNumber } from "./format";

export interface ChartData {
  data: Row[];
  keys: string[]; // the plotted series (measure names, or series values when pivoted)
  x: string;
}

const MAX_POINTS = 200;

/** Shape result rows for Recharts. With `series`, long rows (x, series, y) are pivoted to one column per series value. */
export function chartData(spec: ChartSpec, columns: string[], rows: Row[]): ChartData | null {
  if (!rows.length || !columns.length) return null;
  const x = spec.x && columns.includes(spec.x) ? spec.x : columns[0];
  const ys = (spec.ys && spec.ys.length ? spec.ys : spec.y ? [spec.y] : [])
    .filter((c) => columns.includes(c) && c !== x);
  const measures = ys.length ? ys : columns.filter((c) => c !== x && rows.some((r) => isNumber(r[c]))).slice(0, 1);
  if (!measures.length) return null;
  const toNum = (v: unknown) => (isNumber(v) ? v : v === null || v === undefined ? null : Number(v));

  if (spec.series && columns.includes(spec.series)) {
    const y = measures[0];
    const seriesValues: string[] = [];
    const byX = new Map<string, Row>();
    for (const r of rows) {
      const s = String(r[spec.series] ?? "—");
      if (!seriesValues.includes(s)) seriesValues.push(s);
      const key = String(r[x] ?? "");
      const point = byX.get(key) ?? { [x]: key };
      point[s] = toNum(r[y]);
      byX.set(key, point);
    }
    const data = Array.from(byX.values());
    if (isSortableX(rows, x)) data.sort((a, b) => String(a[x]).localeCompare(String(b[x]), undefined, { numeric: true }));
    return { data: data.slice(0, MAX_POINTS), keys: seriesValues, x };
  }
  const data = rows.slice(0, MAX_POINTS).map((r) => {
    const point: Row = { [x]: String(r[x] ?? "") };
    for (const m of measures) point[m] = toNum(r[m]);
    return point;
  });
  return { data, keys: measures, x };
}

function isSortableX(rows: Row[], x: string): boolean {
  return /year|month|quarter|date|week|day|moy|qoy/i.test(x) || rows.every((r) => isNumber(r[x]));
}

/** Chart types worth offering for this result, in order. */
export function chartChoices(spec: ChartSpec, columns: string[], rows: Row[]): Array<"bar" | "line" | "area" | "pie"> {
  const shaped = chartData(spec, columns, rows);
  if (!shaped || rows.length < 2) return [];
  const choices: Array<"bar" | "line" | "area" | "pie"> = ["bar", "line", "area"];
  if (shaped.keys.length === 1 && shaped.data.length <= 12) choices.push("pie");
  return choices;
}

/** Colors for series: teal first (the query accent), then distinct hues that hold up on light and dark. */
export const SERIES_COLORS = ["#14b8a6", "#8b5cf6", "#f59e0b", "#ec4899", "#0ea5e9", "#84cc16", "#f97316", "#d946ef"];

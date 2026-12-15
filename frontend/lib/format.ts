/** Display helpers shared by tables, charts and tiles. */

const PREFIX = /^([a-z]{1,2}|inv)_/; // TPC-DS column prefixes: d_, i_, ss_, inv_

/** d_year -> Year, ss_ext_sales_price -> Ext sales price, web_revenue -> Web revenue */
export function label(column: string): string {
  const base = column.length > 4 && PREFIX.test(column) ? column.replace(PREFIX, "") : column;
  const text = base.replace(/_/g, " ").trim();
  return text ? text[0].toUpperCase() + text.slice(1) : column;
}

const YEARISH = /(^|_)(year|yr|sk|id|key|number|num|code|zip)$/i;

export function isNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

/** Numbers with separators; years and ids are printed as-is. */
export function formatValue(v: unknown, column = ""): string {
  if (v === null || v === undefined) return "—";
  if (isNumber(v)) {
    if (YEARISH.test(column) || (Number.isInteger(v) && v >= 1900 && v <= 2100 && /year/i.test(column))) return String(v);
    if (Number.isInteger(v)) return v.toLocaleString("en-US");
    return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  if (typeof v === "boolean") return v ? "true" : "false";
  return String(v);
}

/** 1234567 -> 1.23M for axes and tiles. */
export function compact(v: unknown): string {
  if (!isNumber(v)) return String(v ?? "");
  return Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 }).format(v);
}

export function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return value >= 1000 ? `${(value / 1000).toFixed(value >= 10000 ? 0 : 1)}s` : `${Math.round(value)}ms`;
}

export function pct(value: number | null | undefined, digits = 0): string {
  return value === null || value === undefined ? "—" : `${(value * 100).toFixed(digits)}%`;
}

export function when(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

/** "gemini:gemini-3.1-flash-lite" -> "gemini-3.1-flash-lite" */
export function modelName(id?: string | null): string {
  if (!id) return "";
  const i = id.indexOf(":");
  return i >= 0 ? id.slice(i + 1) : id;
}

export function toCsv(columns: string[], rows: Record<string, unknown>[]): string {
  const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  return [columns.map(esc).join(","), ...rows.map((r) => columns.map((c) => esc(r[c])).join(","))].join("\n");
}

export function download(filename: string, content: Blob | string, type = "text/plain") {
  const blob = typeof content === "string" ? new Blob([content], { type }) : content;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function slug(text: string): string {
  return (text || "result").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "result";
}

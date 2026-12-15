import { format } from "sql-formatter";

/** Pretty-print generated SQL; falls back to the original text if it cannot be parsed. */
export function prettySql(sql: string): string {
  try {
    return format(sql, { language: "postgresql", keywordCase: "upper", tabWidth: 2, linesBetweenQueries: 1 });
  } catch {
    return sql;
  }
}

export type TokenKind = "kw" | "fn" | "str" | "num" | "cmt" | "id" | "op" | "ws";
export interface Token { kind: TokenKind; text: string }

const KEYWORDS = new Set(`select from where group by order having limit offset join inner left right full outer cross on as
and or not in is null like ilike between case when then else end distinct union all intersect except with recursive asc desc
nulls first last over partition rows range preceding following current row filter interval true false exists any some
using lateral fetch next only`.split(/\s+/));
const FUNCTIONS = new Set(`sum count avg min max round coalesce nullif cast extract date_trunc lower upper trim length
abs ceil floor greatest least concat substring rank dense_rank row_number lag lead ntile percentile_cont
percentile_disc stddev variance to_char date_part now current_date string_agg array_agg mode`.split(/\s+/));

const PATTERN = /(--[^\n]*|\/\*[\s\S]*?\*\/)|('(?:[^']|'')*')|("(?:[^"]|"")*")|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)|(\s+)|([^\sA-Za-z0-9_'"]+)/g;

/** Small SQL tokenizer for syntax colors; no dependency, never throws. */
export function tokenize(sql: string): Token[] {
  const out: Token[] = [];
  for (const m of Array.from(sql.matchAll(PATTERN))) {
    const [text, cmt, str, quoted, num, word, ws] = m;
    if (cmt) out.push({ kind: "cmt", text });
    else if (str) out.push({ kind: "str", text });
    else if (quoted) out.push({ kind: "id", text });
    else if (num) out.push({ kind: "num", text });
    else if (word) {
      const lower = word.toLowerCase();
      const next = sql.slice((m.index ?? 0) + word.length).trimStart()[0];
      out.push({ kind: KEYWORDS.has(lower) ? "kw" : FUNCTIONS.has(lower) && next === "(" ? "fn" : "id", text });
    } else if (ws) out.push({ kind: "ws", text });
    else out.push({ kind: "op", text });
  }
  return out;
}

/** Split tokens into display lines (whitespace tokens may contain newlines). */
export function tokenLines(tokens: Token[]): Token[][] {
  const lines: Token[][] = [[]];
  for (const t of tokens) {
    const parts = t.text.split("\n");
    parts.forEach((part, i) => {
      if (i > 0) lines.push([]);
      if (part) lines[lines.length - 1].push({ kind: t.kind, text: part });
    });
  }
  return lines;
}

/** Tables named after FROM / JOIN in the query (subquery aliases and CTE names excluded). */
export function tablesInSql(sql: string): string[] {
  const ctes = new Set(Array.from(sql.matchAll(/\b([A-Za-z_]\w*)\s+AS\s*\(/gi)).map((m) => m[1].toLowerCase()));
  const found = Array.from(sql.matchAll(/\b(?:from|join)\s+(?:"?([A-Za-z_][\w]*)"?\.)?"?([A-Za-z_][\w]*)"?/gi))
    .map((m) => m[2].toLowerCase())
    .filter((t) => !ctes.has(t) && !["select", "lateral", "unnest"].includes(t));
  return Array.from(new Set(found));
}

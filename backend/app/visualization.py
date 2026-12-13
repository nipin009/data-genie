"""Automatic visualization selection from query results.

Rules (deterministic, explainable; no model call):
- 1 row with numeric measures -> "kpi" (headline numbers).
- a time column (year, month, quarter, date, ...) + measures -> line; with one
  extra low-cardinality label column the result is pivoted into one line per
  label ("series"), e.g. revenue by channel by year.
- a label column + 1-4 measures, 2-25 rows -> bar (grouped when several
  measures); a small part-to-whole question -> pie.
- label + label + one measure with few distinct values -> grouped bar ("series").
- anything else (wide, long, no measure) -> table.

Numeric columns that are really dimensions (years, months, surrogate keys,
ids) are never plotted as measures.

Returns a ChartSpec dict consumed by the frontend (Recharts):
``{type, x, y, ys, series, reason}``. ``y`` is the first measure (kept for
older clients); ``ys`` lists every measure to plot; ``series`` names the
column whose values become separate lines/bars.
"""
from typing import Dict, List, Optional
import re

DATE_LIKE = re.compile(r"^(\d{4}-\d{2}(-\d{2})?|\d{4}/Q[1-4]|Q[1-4]|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", re.I)
TIME_NAME = re.compile(
    r"(^|_)(year|yr|month|moy|quarter|qoy|qtr|week|day|date|dom|dow|period|time)(_|$)", re.I)
TIME_EXACT = {"month", "week", "day", "date", "quarter", "year", "order_date", "payment_date",
              "review_date", "order_month"}
ID_NAME = re.compile(r"(^|_)(sk|id|key|number|num|code|zip)$", re.I)
SHARE_WORDS = ("share", "breakdown", "proportion", "percent", "distribution", "pie", "split", "mix")
MAX_SERIES = 8
MAX_MEASURES = 4
MAX_BAR_ROWS = 25


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _numeric_cols(columns: List[str], rows: List[Dict]) -> List[str]:
    if not rows:
        return []
    num = []
    for c in columns:
        vals = [r.get(c) for r in rows[:20] if r.get(c) is not None]
        if vals and all(_is_number(v) for v in vals):
            num.append(c)
    return num


def _is_time(col: str, rows: List[Dict]) -> bool:
    if col.lower() in TIME_EXACT or TIME_NAME.search(col):
        return True
    values = [r.get(col) for r in rows[:10] if r.get(col) is not None]
    return bool(values) and all(isinstance(v, str) and DATE_LIKE.search(v) for v in values)


def _distinct(col: str, rows: List[Dict]) -> int:
    return len({str(r.get(col)) for r in rows})


def _spec(kind: str, x: Optional[str], ys: List[str], reason: str, series: Optional[str] = None) -> Dict:
    return {"type": kind, "x": x, "y": ys[0] if ys else None, "ys": list(ys), "series": series, "reason": reason}


def _preferred(measures: List[str], question: str) -> List[str]:
    """Put the measure the question asks about first (e.g. revenue), keep the rest in order."""
    q = question.lower()
    for word in ("revenue", "sales", "profit", "total", "count", "amount"):
        if word in q:
            hit = next((m for m in measures if word in m.lower()), None)
            if hit:
                return [hit] + [m for m in measures if m != hit]
    return measures


def choose_chart(columns: List[str], rows: List[Dict], question: str = "") -> Dict:
    q = (question or "").lower()
    n_rows, n_cols = len(rows), len(columns)
    if n_rows == 0 or n_cols == 0:
        return _spec("table", None, [], "No data to visualize.")
    numeric = _numeric_cols(columns, rows)
    time_cols = [c for c in columns if _is_time(c, rows)]
    id_cols = [c for c in numeric if ID_NAME.search(c) and c not in time_cols]
    measures = _preferred([c for c in numeric if c not in time_cols and c not in id_cols], q)
    labels = [c for c in columns if c not in numeric and c not in time_cols]

    if not measures:
        return _spec("table", None, [], "No numeric measure to plot; showing a table.")
    if n_rows == 1:
        return _spec("kpi", columns[0], measures[:MAX_MEASURES], "A single summary row reads best as headline numbers.")

    # Time series: one time axis, optionally split by one label column.
    if time_cols:
        x = time_cols[0]
        others = [c for c in time_cols[1:] + labels + id_cols if c != x]
        if not others:
            return _spec("line", x, measures[:MAX_MEASURES], "Values over time suit a line chart.")
        if len(others) == 1 and len(measures) == 1 and 2 <= _distinct(others[0], rows) <= MAX_SERIES:
            return _spec("line", x, measures, f"One line per {others[0]} over time.", series=others[0])
        if len(others) == 1 and _distinct(others[0], rows) == 1:
            return _spec("line", x, measures[:MAX_MEASURES], "Values over time suit a line chart.")

    if n_rows > MAX_BAR_ROWS:
        return _spec("table", columns[0], measures, f"{n_rows} rows is too many for a readable chart; showing a table.")

    # Categories.
    dims = labels + id_cols + time_cols
    if len(dims) == 1:
        x = dims[0]
        if len(measures) == 1 and n_rows <= 7 and any(w in q for w in SHARE_WORDS):
            return _spec("pie", x, measures, "A small part-to-whole breakdown suits a pie chart.")
        return _spec("bar", x, measures[:MAX_MEASURES],
                     "Comparing categories suits a bar chart." if len(measures) == 1
                     else "Several measures per category suit a grouped bar chart.")
    if len(dims) == 2 and len(measures) == 1:
        a, b = dims
        x, series = (a, b) if _distinct(a, rows) >= _distinct(b, rows) else (b, a)
        if 2 <= _distinct(series, rows) <= MAX_SERIES:
            return _spec("bar", x, measures, f"Grouped bars compare each {series}.", series=series)
    return _spec("table", None, [], "Wide or multi-column result is best explored as a table.")

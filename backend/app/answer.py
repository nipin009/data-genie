"""Natural-language answers strictly grounded in DB results.

Never invents numbers: every figure is extracted from rows. Handles empty
results, single KPIs, grouped breakdowns, and row listings.
"""
from decimal import ROUND_HALF_UP, Decimal
import re
from typing import Dict, List, Optional


_CENT = Decimal("0.01")


def _fmt(v) -> str:
    """Two decimals, rounded half-up from the value as printed, not its binary float.

    753644.965 stored as a float is 753644.96499..., which ``f"{v:.2f}"`` turns
    into .96; money must read .97.
    """
    if isinstance(v, Decimal):
        return f"{v.quantize(_CENT, rounding=ROUND_HALF_UP):,}"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        return f"{Decimal(repr(v)).quantize(_CENT, rounding=ROUND_HALF_UP):,}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _cell(column: str, value) -> str:
    """Like _fmt, but years and identifiers are printed as-is (1998, not 1,998)."""
    if isinstance(value, int) and not isinstance(value, bool) and _PLAIN_INT.search(column or ""):
        return str(value)
    return _fmt(value)


_PLAIN_INT = re.compile(r"(^|_)(year|yr|sk|id|key|number|num|code|zip)$", re.I)


def _label(column: str) -> str:
    base = re.sub(r"^([a-z]{1,2}|inv)_", "", column) if len(column) > 4 else column
    text = base.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else column


def _plural(column: str) -> str:
    word = _label(column).lower()
    return word if word.endswith("s") else word[:-1] + "ies" if word.endswith("y") else word + "s"


def _described(columns: List[str], row: Dict) -> str:
    """One row in words: "**Brooklyn** — crashes 2025: 26,711, crash change: -228"; "Crash count: 5" for a lone figure."""
    row = {c: int(v) if isinstance(v, float) and v.is_integer() and abs(v) < 1e15 else v for c, v in row.items()}
    names = [c for c in columns if isinstance(row.get(c), str)]
    if len(columns) == 1:
        return f"{_label(columns[0])}: {_cell(columns[0], row.get(columns[0]))}"
    lead = names[0] if names and names[0] == columns[0] else None
    rest = ", ".join(f"{_label(c).lower()}: {'not recorded' if row.get(c) is None else _cell(c, row.get(c))}"
                     for c in columns if c != lead)
    return f"**{row[lead]}** — {rest}" if lead else rest[:1].upper() + rest[1:]


def _series_line(name: str, x: str, points: List[Dict], y: str, over_time: bool) -> str:
    values = [p for p in points if isinstance(p.get(y), (int, float, Decimal)) and not isinstance(p.get(y), bool)]
    if not values:
        return f"- **{name}**: no values"
    top = max(values, key=lambda p: p[y])
    if over_time and len(values) > 1:
        first, last = values[0], values[-1]
        return (f"- **{name}**: {_fmt(first[y])} in {_cell(x, first.get(x))} → {_fmt(last[y])} in {_cell(x, last.get(x))}; "
                f"highest {_fmt(top[y])} in {_cell(x, top.get(x))}")
    return f"- **{name}**: highest {_fmt(top[y])} for {_cell(x, top.get(x))}"


def _multi_series(columns: List[str], rows: List[Dict], chart: Optional[Dict]) -> Optional[str]:
    """One bullet per plotted series, for charts with several measures or a series column."""
    if not chart or chart.get("type") not in ("line", "bar"):
        return None
    x = chart.get("x")
    ys = [y for y in (chart.get("ys") or []) if y in columns]
    series = chart.get("series")
    if not x or x not in columns or not ys or (len(ys) < 2 and not series):
        return None
    over_time = chart.get("type") == "line"
    if series and series in columns:
        y = ys[0]
        groups: Dict[str, List[Dict]] = {}
        for r in rows:
            groups.setdefault(str(r.get(series)), []).append(r)
        if over_time:
            for points in groups.values():
                points.sort(key=lambda r: str(r.get(x)))
        lines = [_series_line(f"{name}", x, points, y, over_time) for name, points in list(groups.items())[:8]]
        head = f"{_label(y)} by {_label(x).lower()} for {len(groups)} {_label(series).lower()} values:"
    else:
        lines = [_series_line(_label(y), x, rows, y, over_time) for y in ys[:6]]
        head = f"For {len(rows)} {_plural(x)}:"
    return head + "\n\n" + "\n".join(lines)


def grounded_answer(question: str, columns: List[str], rows: List[Dict], chart: Optional[Dict] = None) -> str:
    n = len(rows)
    if n and all(v is None for r in rows for v in r.values()):
        n = 0  # e.g. SUM over no rows returns a single NULL
    if n == 0:
        return ("I found no matching data for that question. Try widening the date range, "
                "removing a filter, or checking the spelling of names.")
    if n == 1 and len(columns) <= 4:
        return _described(columns, rows[0]) + "."
    multi = _multi_series(columns, rows, chart)
    if multi:
        return multi
    # time series
    if chart and chart.get("type") == "line" and len(columns) >= 2 and not chart.get("series"):
        x, y = columns[0], chart.get("y") or columns[1]
        first, last = rows[0], rows[-1]
        peak = max(rows, key=lambda r: (r.get(y) or 0) if isinstance(r.get(y), (int, float)) else 0)
        return (f"{_label(y)} went from {_fmt(first.get(y))} "
                f"({_cell(x, first.get(x))}) to {_fmt(last.get(y))} ({_cell(x, last.get(x))}), peaking at {_fmt(peak.get(y))} in {_cell(x, peak.get(x))}.")
    # categorical breakdown
    if len(columns) == 2 and n <= 20:
        name, y = columns
        items = "; ".join(f"{_cell(columns[0], r[columns[0]])}: {_fmt(r[columns[1]])}" for r in rows[:5])
        more = f" (+{n-5} more)" if n > 5 else ""
        ranked = [r for r in rows if isinstance(r[y], (int, float, Decimal)) and not isinstance(r[y], bool)]
        if len(ranked) < 2:
            return f"Here are the {n} results. {items}{more}."
        high, low = max(ranked, key=lambda r: r[y]), min(ranked, key=lambda r: r[y])
        label = _label(y).lower()
        if high[y] == low[y]:
            return f"All {n} rows have the same {label}: {_fmt(high[y])}. {items}{more}."
        first, last = ("highest", high), ("lowest", low)
        if rows[0][y] == low[y]:  # sorted upwards, or the smallest few were asked for
            first, last = last, first
        return (f"{_cell(name, first[1][name])} has the {first[0]} {label} of the {n} shown, {_fmt(first[1][y])}; "
                f"{_cell(name, last[1][name])} has the {last[0]}, {_fmt(last[1][y])}. Breakdown: {items}{more}.")
    if len(columns) == 1:
        shown = [_cell(columns[0], r[columns[0]]) for r in rows[:15] if r[columns[0]] is not None]
        more = f" and {n - len(shown)} more" if n > len(shown) else ""
        return f"{n} {'result' if n == 1 else 'results'}: {', '.join(shown)}{more}."
    # row listing
    shown = min(n, 5)
    more = f"\n\nThe table has {n - shown} more." if n > shown else ""
    head = "\n".join(f"- {_described(columns[:5], r)}" for r in rows[:shown])
    return f"Here {'is the result' if n == 1 else f'are the first {shown} of {n} results' if n > shown else f'are the {n} results'}:\n\n{head}{more}"

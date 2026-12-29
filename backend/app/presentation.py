"""Presentation helpers for the chat UI: how the question was read, the steps it
took, and follow-up suggestions.

Everything here is derived deterministically from the plan, the trace and the
returned rows. No model call is made and nothing new is claimed about the data.
"""
import re
from typing import Any, Dict, List, Optional

# Workflow nodes in display order, with the label the UI shows for each.
STEP_LABELS = {
    "cache_lookup": "Cache", "classify": "Understand", "retrieve": "Plan", "generate": "Write SQL",
    "investigate": "Investigate", "validate": "Validate", "repair": "Repair", "execute": "Run query",
}
_PREFIX = re.compile(r"^([a-z]{1,2}|inv)_")  # TPC-DS column prefixes: d_, i_, ss_, inv_


def humanize(column: str) -> str:
    """d_year -> year, i_category -> category, total_revenue -> total revenue."""
    column = (column or "").rsplit(".", 1)[-1]  # date_dim.d_year -> d_year
    name = _PREFIX.sub("", column) if _PREFIX.match(column) and len(column) > 4 else column
    return name.replace("_", " ").strip()


_CALL = re.compile(r"^\s*(\w+)\s*\((.*)\)\s*$", re.S)


def metric_text(metric: str) -> str:
    """Planner metrics may be SQL expressions: SUM(ss_ext_sales_price) -> "sum of ext sales price"."""
    match = _CALL.match(metric or "")
    if not match:
        return humanize(metric)
    inner = re.sub(r"^\w+\.", "", match.group(2).strip())
    inner = re.sub(r"^distinct\s+", "", inner, flags=re.I)
    if not re.fullmatch(r"[\w*]+", inner):
        return f"{match.group(1).lower()} (calculated)"
    return f"{match.group(1).lower()} of {humanize(inner) if inner != '*' else 'rows'}"


def _filter_text(item: Dict[str, Any]) -> str:
    target = humanize(item.get("column") or item.get("field") or "")
    op, value, end = item.get("operator"), item.get("value"), item.get("end_value")
    if end is not None:
        return f"{target} from {value} to {end}"
    readable = {"equals": "=", "year": "in", "contains": "contains", "last_days": "in the last",
                "last_months": "in the last", "gte": "≥", "lte": "≤", "gt": ">", "lt": "<"}.get(op, op or "")
    suffix = " days" if op == "last_days" else " months" if op == "last_months" else ""
    return f"{target} {readable} {value}{suffix}".strip()


def interpretation(spec: Optional[Dict[str, Any]], chart: Optional[Dict[str, Any]] = None,
                   tables: Optional[List[str]] = None) -> str:
    """One line such as "revenue · by year, channel · year in 2002 · top 10"."""
    spec = spec or {}
    chart = chart or {}
    measures = [metric_text(m) for m in (spec.get("metrics") or chart.get("ys") or [])]
    dims = [humanize(d) for d in (spec.get("dimensions") or [])]
    if not dims:
        dims = [humanize(c) for c in (chart.get("x"), chart.get("series")) if c]
    parts = []
    if measures:
        parts.append(", ".join(dict.fromkeys(measures)))
    if dims:
        parts.append("by " + ", ".join(dict.fromkeys(dims)))
    filters = [_filter_text(f) for f in (spec.get("filters") or []) if isinstance(f, dict)]
    if filters:
        parts.append("where " + "; ".join(filters))
    if spec.get("top_n"):
        direction = "bottom" if spec.get("sort_direction") == "asc" else "top"
        parts.append(f"{direction} {spec['top_n']}")
    if not parts and tables:
        parts.append("from " + ", ".join(tables[:4]))
    return " · ".join(parts)


def steps(trace: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Timed workflow steps in display order, e.g. [{"node": "generate", "label": "Write SQL", "ms": 812.4}]."""
    timings = (trace or {}).get("timings") or {}
    return [{"node": node, "label": label, "ms": timings[node]} for node, label in STEP_LABELS.items()
            if node in timings]


def follow_ups(question: str, columns: List[str], rows: List[Dict[str, Any]], chart: Optional[Dict[str, Any]],
               spec: Optional[Dict[str, Any]] = None, limit: int = 3) -> List[str]:
    """Short next questions built from what this answer contains."""
    if not rows:
        return []
    chart = chart or {}
    spec = spec or {}
    q = (question or "").rstrip(" ?.")
    x, series = chart.get("x"), chart.get("series")
    measure = chart.get("y")
    out: List[str] = []
    if x and re.search(r"year", x, re.I) and len(rows) > 1:
        out.append(f"{q}, by quarter")
    if x and not re.search(r"year|month|date|quarter|week", x, re.I) and len(rows) > 5 and not spec.get("top_n"):
        out.append(f"{q}: only the top 5 {humanize(x)}")
    if series:
        out.append(f"{q}: only the largest {humanize(series)}")
    if measure and "profit" not in q.lower() and re.search(r"revenue|sales", measure, re.I):
        out.append(f"{q}, showing net profit instead")
    if spec.get("top_n") and spec.get("sort_direction") != "asc":
        out.append(f"{q}: the bottom {spec['top_n']} instead")
    return list(dict.fromkeys(out))[:limit]

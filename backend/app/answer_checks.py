"""Checks on a result after it runs, the assumptions behind it, and how far to trust it.

- ``diagnose_empty``: when nothing matches, re-count with each filter removed in
  turn, so the answer can say which filter emptied it ("no rows for year =
  2004; without that filter there are 12").
- ``result_checks``: values that cannot be right (a share above 100%, a negative
  count) and rankings that returned fewer groups than asked for.
- ``assumptions``: what the answer took for granted, in plain words: the as-of
  date behind "last year", what an all-channel measure adds up, that all years
  are included when no period was named, values read from words (widowed -> W).
- ``confidence``: high / medium / low with reasons, from where the SQL came
  from, whether independent candidates agreed and the checks above.

No model calls: everything is read from the plan, the SQL and the rows.
"""
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import sqlglot
import sqlglot.expressions as exp

_RELATIVE = re.compile(r"\b(last|this|previous|prior|current|latest|recent|recently|ago|today|yesterday|"
                       r"ytd|year to date|so far)\b", re.I)
_PERIOD = re.compile(r"\b(19|20)\d{2}\b|\b(january|february|march|april|may|june|july|august|september|"
                     r"october|november|december|quarter|q[1-4]|month|monthly|week|weekly|year|yearly|annual|"
                     r"daily|day|date|period|season|holiday|weekend|weekday)s?\b", re.I)
_SHARE = re.compile(r"(share|pct|percent|percentage)", re.I)
_COUNT = re.compile(r"(^|_)(count|num|number|transactions|orders|customers|units|quantity|qty)(_|$)", re.I)


def is_empty(rows: Sequence[Dict[str, Any]]) -> bool:
    """No rows, or only rows of NULLs (SUM over nothing returns one NULL row)."""
    return not rows or all(v is None for r in rows for v in r.values())


# ---- empty results -----------------------------------------------------------------------
def _predicates(tree: exp.Expression) -> List[exp.Expression]:
    """Simple filter conditions (column compared with literals) in every WHERE clause."""
    out = []
    for where in tree.find_all(exp.Where):
        for cond in where.find_all(exp.EQ, exp.In, exp.Between, exp.GTE, exp.LTE, exp.GT, exp.LT, exp.Like,
                                   exp.ILike):
            if isinstance(cond.this, exp.Column) and cond.find(exp.Literal) is not None \
                    and not any(isinstance(n, exp.Column) for n in [*(cond.expressions or []), cond.expression]
                                if n is not None):
                out.append(cond)
    return out


def _label(cond: exp.Expression, names: Dict[str, str]) -> str:
    column = cond.this.name
    shown = names.get(column.lower(), column)
    text = cond.sql()
    return text.replace(cond.this.sql(), shown, 1)


def diagnose_empty(sql: str, run_rows: Callable[[str], Optional[List[Dict[str, Any]]]],
                   names: Optional[Dict[str, str]] = None, dialect: str = "postgres", limit: int = 3) -> List[str]:
    """Which filters leave nothing: each one is dropped in turn and the query run again.

    ``run_rows(sql)`` returns the rows of a query, or None when it could not
    run (no free query slot, timeout); those filters are skipped. A total over
    nothing (one row of NULLs) counts as empty, as it does for the answer.
    """
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return []
    seen: Dict[str, List[exp.Expression]] = {}
    for cond in _predicates(tree):
        seen.setdefault(cond.sql(), []).append(cond)
    findings = []
    for key in list(seen)[:limit]:
        trial = tree.copy()
        for cond in _predicates(trial):
            if cond.sql() == key:
                cond.replace(exp.true())
        rows = run_rows(trial.sql(dialect=dialect))
        if rows is not None and not is_empty(rows):
            found = "a result" if len(rows) == 1 else f"{len(rows)} result rows"
            findings.append(f"No data matches {_label(seen[key][0], names or {})}; without that filter there "
                            f"would be {found}.")
    return findings


# ---- result checks -----------------------------------------------------------------------
def result_checks(columns: Sequence[str], rows: Sequence[Dict[str, Any]], top_n: Optional[int] = None
                  ) -> List[Dict[str, str]]:
    found: List[Dict[str, str]] = []
    for col in columns:
        values = [r.get(col) for r in rows if isinstance(r.get(col), (int, float)) and not isinstance(r.get(col), bool)]
        if not values:
            continue
        if _SHARE.search(col) and any(abs(v) > 100.0001 for v in values):
            found.append({"code": "share_out_of_range",
                          "message": f"{col} has values above 100%, which a share cannot have."})
        if _COUNT.search(col) and any(v < 0 for v in values):
            found.append({"code": "negative_count", "message": f"{col} has negative values, which a count cannot have."})
    if top_n and rows and not is_empty(rows) and len(rows) < top_n:
        found.append({"code": "fewer_than_top_n",
                      "message": f"Only {len(rows)} group{'s' if len(rows) != 1 else ''} exist, fewer than the "
                                 f"{top_n} asked for."})
    return found


# ---- assumptions -------------------------------------------------------------------------
def assumptions(question: str, as_of: Optional[str] = None, plan: Optional[Dict[str, Any]] = None,
                model=None, sql_filters: Sequence[str] = (), date_columns: Sequence[str] = (),
                uses_fact: bool = True, value_filters: Sequence[Tuple[str, str]] = (),
                live: bool = False) -> List[str]:
    """Plain-words assumptions. ``sql_filters`` are filter texts read from the SQL (column = value)."""
    out: List[str] = []
    if as_of and _RELATIVE.search(question or ""):
        out.append(f"Dates are relative to {as_of}, the latest date in this data.")
    elif live and _RELATIVE.search(question or ""):
        from .timeutil import today
        out.append(f"Dates are relative to today, {today().isoformat()}.")
    measures = (plan or {}).get("measures") or []
    if model is not None:
        for name in measures:
            m = model.measures.get(name)
            if m is not None and m.sum_of:
                channels = sorted({model.measures[p].fact.replace("_", " ") for p in m.sum_of})
                out.append(f"{name.replace('_', ' ').capitalize()} adds up {', '.join(channels[:-1])} and "
                           f"{channels[-1]}.")
            elif m is not None and model.facts[m.fact].snapshot and not _pinned(plan, model):
                out.append("Inventory is the average weekly total, since no single week was named.")
        if (plan or {}).get("top_n"):
            dims = [d for d in (plan or {}).get("group_by") or [] if d in model.dimensions]
            if dims:
                out.append(f"Results with no {dims[0].replace('_', ' ')} are left out of the ranking.")
    date_cols = {c.lower() for c in date_columns}
    has_date_filter = any(f.split(" ", 1)[0].lower() in date_cols for f in sql_filters)
    if uses_fact and date_cols and not has_date_filter and not _PERIOD.search(question or ""):
        out.append("All dates in the data are included, since no period was named.")
    q = (question or "").lower()
    for label, value in value_filters:
        if not re.search(r"(?<![a-z0-9])" + re.escape(str(value).lower()) + r"(?![a-z0-9])", q):
            out.append(f"Read as {label} = {value}.")
    return out


def _pinned(plan: Dict[str, Any], model) -> bool:
    for d in plan.get("group_by") or []:
        dim = model.dimensions.get(d)
        if dim is not None and dim.role == "date" and dim.type == "date":
            return True
    for f in plan.get("filters") or []:
        dim = model.dimensions.get(f.get("dimension"))
        if dim is not None and dim.role == "date" and dim.type == "date" and len(f.get("values") or []) == 1 \
                and f.get("operator", "equals") == "equals":
            return True
    return False


# ---- confidence --------------------------------------------------------------------------
def confidence(source: Optional[str], consensus: Optional[Dict[str, Any]], repaired: bool,
               checks: Sequence[Dict[str, str]], empty: bool,
               review: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """``review`` is set when the answering loop checked the rows against the question (app/agent.py)."""
    reasons: List[str] = []
    agree = (consensus or {}).get("agree")
    if source == "verified":
        level, reasons = "high", ["Uses the SQL of a verified example."]
    elif source == "compiled":
        level, reasons = "medium", ["Built by code from governed definitions."]
    elif source == "cached":
        level, reasons = "medium", ["Reuses a query answered and checked earlier."]
    else:
        level, reasons = "medium", ["SQL written by the model and checked by the guardrails."]
    if agree is True:
        level = "high"
        reasons.append(f"{consensus.get('candidates', 2)} independently written queries give the same result.")
    elif agree is False:
        level = "low"
        reasons.append("Another reading of the question gives a different result.")
    if review and review.get("cut_short"):
        level = "low"
        reasons.append("The model stopped responding before it could check this result against the question.")
    elif review:
        reasons.append("The rows were checked against each part of the question.")
        if review.get("confirmed"):
            level = "high"
            reasons.append("Two separately written queries give the same result.")
    if repaired:
        level = "low" if level == "low" else "medium"
        reasons.append("The first query failed a check and was repaired.")
    if any(c.get("code") in ("share_out_of_range", "negative_count") for c in checks):
        level = "low"
        reasons.append("Some values cannot be right; see the checks.")
    if empty:
        level = "low" if level == "low" else "medium"
        reasons.append("Nothing matched, so there is no value to cross-check.")
    return {"level": level, "reasons": reasons}

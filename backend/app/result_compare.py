"""Compare two query results the way a person would: same rows, whatever the column names.

Shared by the golden benchmark (answer vs reference) and the candidate
selection in the workflow (one candidate's result vs another's).
"""
import datetime as _dt
import decimal
import itertools
import re
from collections import Counter
from typing import Any, Dict, List

_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


def _norm(value: Any) -> Any:
    """Comparable form: numbers to 2 decimals, dates to YYYY-MM-DD, text case-folded."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, decimal.Decimal)):
        return round(float(value), 2)
    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()[:10]
    text = str(value).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?([+-]\d{2}:?\d{2}|Z)?)?$", text):
        return text[:10]
    month = _MONTH.match(text)
    if month:
        return f"{month.group(1)}-{month.group(2)}-01"
    try:
        return round(float(text), 2)
    except ValueError:
        return text.casefold()


def _columns(result: Dict[str, Any]) -> List[str]:
    cols = list(result.get("columns") or [])
    if not cols and result.get("rows"):
        cols = list(result["rows"][0].keys())
    return cols


def results_match(actual: Dict[str, Any], expected: Dict[str, Any], ordered: bool = False) -> bool:
    """True when every reference column maps to a distinct answer column and the rows agree.

    Answer columns may be named differently and extra answer columns are allowed
    (e.g. an id next to a name); row order matters only when ``ordered``.
    """
    if actual.get("truncated"):
        return False
    a_rows, e_rows = actual.get("rows") or [], expected.get("rows") or []
    if len(a_rows) != len(e_rows):
        return False
    a_cols, e_cols = _columns(actual), _columns(expected)
    if not e_cols:
        return not a_rows
    if len(a_cols) < len(e_cols):
        return False
    a_vec = {c: [_norm(r.get(c)) for r in a_rows] for c in a_cols}
    e_vec = {c: [_norm(r.get(c)) for r in e_rows] for c in e_cols}

    def key(values):
        return sorted(values, key=lambda v: (v is None, str(type(v)), str(v)))
    candidates = [[a for a in a_cols if key(a_vec[a]) == key(e_vec[e])] for e in e_cols]
    if any(not c for c in candidates):
        return False
    expected_rows = [tuple(e_vec[c][i] for c in e_cols) for i in range(len(e_rows))]
    for mapping in itertools.product(*candidates):
        if len(set(mapping)) != len(mapping):
            continue
        got = [tuple(a_vec[c][i] for c in mapping) for i in range(len(a_rows))]
        if (got == expected_rows) if ordered else (Counter(got) == Counter(expected_rows)):
            return True
        if len(candidates) > 8:  # bound the search on very wide results
            break
    return False

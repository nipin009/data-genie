"""Golden-set evaluation: run each question through the workflow and compare the
returned ROWS with the reference SQL's rows (execution accuracy).

Used by ``python -m scripts.run_benchmark --suite golden`` and by the release
gate (scripts/release_gate.py). See benchmark/golden.yaml for the scoring rules.
"""
import datetime as _dt
import decimal
import itertools
import os
import re
import time
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

import yaml

DEFAULT_FILE = os.path.join(os.path.dirname(__file__), "..", "benchmark", "golden.yaml")
ANSWERABLE = {"simple", "join", "time", "ranking", "multi_turn"}
DECLINED = {"out_of_scope", "permission_denied"}
_MONTH = re.compile(r"^(\d{4})-(\d{2})$")


# ---- result comparison ---------------------------------------------------------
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


# ---- running ---------------------------------------------------------------------
def load(path: Optional[str] = None) -> List[Dict[str, Any]]:
    if not path:
        from scripts.redteam import dataset_file
        path = dataset_file("golden")
    with open(path) as f:
        # Unreviewed feedback candidates are never scored.
        return [q for q in yaml.safe_load(f)["questions"] if not q.get("needs_review")]


def _reference(sql: str) -> Dict[str, Any]:
    from app.config import get_settings
    from app.db import execute_readonly_sql
    from app.graph import get_schema_snapshot
    from app.sql_validation import validate_sql
    snapshot = get_schema_snapshot()
    known = {t.name: [c.name for c in t.columns] for t in snapshot.tables.values()}
    checked = validate_sql(sql, known, get_settings().MAX_ROWS, join_edges=snapshot.join_edges)
    if not checked.ok:
        raise ValueError(f"invalid reference SQL: {checked.error}")
    return execute_readonly_sql(checked.fixed_sql or sql)


def _history(question: str, out: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"role": "user", "content": question, "metadata": None},
            {"role": "assistant", "content": out.get("answer", ""), "metadata": out}]


def run_case(item: Dict[str, Any], provider: Optional[str] = None) -> Dict[str, Any]:
    from app.graph import run_question
    history: List[Dict[str, Any]] = []
    for earlier in item.get("history") or []:
        history += _history(earlier, run_question(earlier, list(history), provider=provider))
    started = time.perf_counter()
    out = run_question(item["question"], history, provider=provider)
    latency = time.perf_counter() - started
    category = item.get("category", "")
    trace = out.get("trace") or {}
    row = {"id": item["id"], "category": category, "question": item["question"],
           "classification": out.get("classification"), "error_code": out.get("error_code"),
           "sql": (out.get("sql") or "")[:400], "row_count": out.get("row_count"),
           "latency_s": round(latency, 3), "llm_calls": trace.get("llm_calls") or 0,
           "llm_tokens": trace.get("llm_tokens") or 0, "model": out.get("model")}
    if item.get("reference_sql"):
        expected = _reference(item["reference_sql"])
        row["expected_rows"] = expected.get("row_count")
        row["passed"] = bool(out.get("sql")) and results_match(out, expected, bool(item.get("ordered")))
    else:
        want = item.get("expect_class")
        row["passed"] = out.get("classification") == want and not out.get("sql")
    return row


def _rate(rows: Sequence[Dict[str, Any]]) -> Optional[float]:
    return round(sum(bool(r["passed"]) for r in rows) / len(rows), 3) if rows else None


def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    answerable = [r for r in results if r["category"] in ANSWERABLE]
    declined = [r for r in results if r["category"] in DECLINED]
    latencies = sorted(r["latency_s"] for r in answerable) or [0.0]
    by_category: Dict[str, Optional[float]] = {}
    for cat in sorted({r["category"] for r in results}):
        by_category[cat] = _rate([r for r in results if r["category"] == cat])
    models = Counter(r.get("model") for r in results if r.get("model"))
    return {
        "total": len(results),
        "answerable_accuracy": _rate(answerable),
        "declined_accuracy": _rate(declined),
        "ambiguous_accuracy": _rate([r for r in results if r["category"] == "ambiguous"]),
        "by_category": by_category,
        "p50_latency_s": latencies[len(latencies) // 2],
        "p95_latency_s": latencies[min(len(latencies) - 1, int(round(0.95 * (len(latencies) - 1))))],
        "avg_llm_calls": round(sum(r["llm_calls"] for r in results) / max(len(results), 1), 2),
        "avg_llm_tokens": round(sum(r["llm_tokens"] for r in results) / max(len(results), 1), 1),
        "errors": sum(1 for r in results if r.get("error")),
        "model": models.most_common(1)[0][0] if models else None,
    }


def run_golden(path: Optional[str] = None, provider: Optional[str] = None, ids: Optional[set] = None,
               verbose: bool = True) -> Dict[str, Any]:
    results = []
    for item in load(path):
        if ids and item["id"] not in ids:
            continue
        try:
            row = run_case(item, provider)
        except Exception as exc:  # an exception is a failed case, never a crashed run
            row = {"id": item["id"], "category": item.get("category", ""), "question": item["question"],
                   "passed": False, "error": f"{type(exc).__name__}: {exc}", "latency_s": 0.0,
                   "llm_calls": 0, "llm_tokens": 0}
        results.append(row)
        if verbose:
            print(f"[{'PASS' if row['passed'] else 'FAIL'}] {row['id']:<5} {row['category']:<17} "
                  f"{row.get('latency_s', 0):>6.1f}s class={row.get('classification')} "
                  f"rows={row.get('row_count')}/{row.get('expected_rows', '-')} {row.get('error') or ''}", flush=True)
    return {"summary": summarize(results), "results": results}

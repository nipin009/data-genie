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
from typing import Any, Callable, Dict, List, Optional, Sequence

import yaml

DEFAULT_FILE = os.path.join(os.path.dirname(__file__), "..", "benchmark", "golden.yaml")
ANSWERABLE = {"simple", "join", "time", "ranking", "multi_turn", "value", "multi_channel", "returns",
              "inventory", "demographics", "comparison"}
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


def _without_null_rows(result: Dict[str, Any]) -> Dict[str, Any]:
    cols = _columns(result)
    rows = [r for r in result.get("rows") or [] if all(r.get(c) is not None for c in cols)]
    return {**result, "columns": cols, "rows": rows}


def analytical_match(actual: Dict[str, Any], expected: Dict[str, Any], ordered: bool = False) -> bool:
    """``results_match``, or a match once a single NULL group row is set aside.

    A reviewer accepts "by location type" with or without the customers whose
    location type is unknown; a strict row comparison does not. At most one row
    with a NULL may be dropped from each side, and at least one row must remain,
    so a wrong answer cannot pass by being mostly NULL.
    """
    if results_match(actual, expected, ordered):
        return True
    if actual.get("truncated"):
        return False
    a, e = _without_null_rows(actual), _without_null_rows(expected)
    dropped_a = len(actual.get("rows") or []) - len(a["rows"])
    dropped_e = len(expected.get("rows") or []) - len(e["rows"])
    if not (dropped_a or dropped_e) or dropped_a > 1 or dropped_e > 1 or not e["rows"]:
        return False
    return results_match(a, e, ordered)


# ---- outcomes --------------------------------------------------------------------
# Mirrors app.graph.SERVICE_ERRORS (a test keeps them equal): the model or the
# database could not be reached, so the case says nothing about answer quality.
SERVICE_ERRORS = {"db_busy", "llm_busy", "llm_timeout", "llm_unavailable", "deadline_exceeded", "cancelled"}
# correct: right answer (or rightly declined). wrong_executed: SQL ran and gave a
# wrong answer, or answered what should have been declined: the dangerous kind.
# no_answer: refused, asked to clarify, or took the wrong route without running SQL.
# not_run: a service error, after retries; excluded from accuracy, and a run
# with any such case is incomplete.
OUTCOMES = ("correct", "wrong_executed", "no_answer", "not_run")


def outcome_of(out: Dict[str, Any], correct: bool, history_errors: Sequence[Optional[str]] = ()) -> str:
    if out.get("error_code") in SERVICE_ERRORS or any(code in SERVICE_ERRORS for code in history_errors):
        return "not_run"
    if correct:
        return "correct"
    if out.get("sql") and not out.get("error_code"):
        return "wrong_executed"
    return "no_answer"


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
    history_errors: List[Optional[str]] = []
    for earlier in item.get("history") or []:
        earlier_out = run_question(earlier, list(history), provider=provider)
        history_errors.append(earlier_out.get("error_code"))
        history += _history(earlier, earlier_out)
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
        ordered = bool(item.get("ordered"))
        answered = bool(out.get("sql"))
        row["passed"] = answered and results_match(out, expected, ordered)
        row["analytical_pass"] = answered and analytical_match(out, expected, ordered)
    else:
        want = item.get("expect_class")
        row["passed"] = row["analytical_pass"] = out.get("classification") == want and not out.get("sql")
    row["outcome"] = outcome_of(out, row["analytical_pass"], history_errors)
    if row["outcome"] == "not_run":
        row["passed"] = row["analytical_pass"] = False
    return row


def _rate(rows: Sequence[Dict[str, Any]], field: str = "passed") -> Optional[float]:
    return round(sum(bool(r.get(field)) for r in rows) / len(rows), 3) if rows else None


def row_outcome(row: Dict[str, Any]) -> str:
    """A result row's outcome; rows from files written before outcomes existed are inferred."""
    if row.get("outcome") in OUTCOMES:
        return row["outcome"]
    if row.get("error") or row.get("error_code") in SERVICE_ERRORS:
        return "not_run"
    return "correct" if row.get("passed") else ("wrong_executed" if row.get("sql") else "no_answer")


def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Scores count only cases that ran: a quota error is not a wrong answer.

    ``complete`` is False when any case did not run; such a run cannot pass the
    release gate, whatever its accuracy on the rest.
    """
    ran = [r for r in results if row_outcome(r) != "not_run"]
    answerable = [r for r in ran if r["category"] in ANSWERABLE]
    declined = [r for r in ran if r["category"] in DECLINED]
    latencies = sorted(r["latency_s"] for r in answerable) or [0.0]
    by_category: Dict[str, Optional[float]] = {}
    for cat in sorted({r["category"] for r in results}):
        by_category[cat] = _rate([r for r in ran if r["category"] == cat])
    outcomes = Counter(row_outcome(r) for r in results)
    by_category_outcomes = {
        cat: dict(Counter(row_outcome(r) for r in results if r["category"] == cat))
        for cat in sorted({r["category"] for r in results})}
    models = Counter(r.get("model") for r in results if r.get("model"))
    return {
        "total": len(results),
        "ran": len(ran),
        "complete": len(ran) == len(results),
        "outcomes": {name: outcomes.get(name, 0) for name in OUTCOMES},
        "answerable_accuracy": _rate(answerable),
        "answerable_accuracy_analytical": _rate(answerable, "analytical_pass"),
        "wrong_executed_rate": (round(sum(row_outcome(r) == "wrong_executed" for r in ran) / len(ran), 3)
                                if ran else None),
        "declined_accuracy": _rate(declined),
        "ambiguous_accuracy": _rate([r for r in ran if r["category"] == "ambiguous"]),
        "by_category": by_category,
        "by_category_outcomes": by_category_outcomes,
        "p50_latency_s": latencies[len(latencies) // 2],
        "p95_latency_s": latencies[min(len(latencies) - 1, int(round(0.95 * (len(latencies) - 1))))],
        "avg_llm_calls": round(sum(r["llm_calls"] for r in ran) / max(len(ran), 1), 2),
        "avg_llm_tokens": round(sum(r["llm_tokens"] for r in ran) / max(len(ran), 1), 1),
        "errors": sum(1 for r in results if r.get("error")),
        "model": models.most_common(1)[0][0] if models else None,
    }


def prepare_environment(provider: Optional[str] = None, use_cache: bool = False) -> None:
    """Settings for a measurement run, applied before the first question.

    Caches are off unless asked for, so every case measures the current pipeline
    rather than an answer cached from an earlier version. A hosted Gemini key is
    paced (12 requests/min if GEMINI_REQUESTS_PER_MINUTE is unset): the free
    tier allows 15, and unpaced bursts open the circuit breaker for every case after.
    """
    from app.config import get_settings
    if not use_cache:
        os.environ["SQL_CACHE_SIZE"] = "0"
        os.environ["RESULT_CACHE_SIZE"] = "0"
    get_settings.cache_clear()
    settings = get_settings()
    uses_gemini = (provider or getattr(settings, "LLM_PROVIDER", "")) == "gemini"
    if uses_gemini and not int(getattr(settings, "GEMINI_REQUESTS_PER_MINUTE", 0) or 0):
        os.environ["GEMINI_REQUESTS_PER_MINUTE"] = "12"
        get_settings.cache_clear()


def _error_row(item: Dict[str, Any], exc: Exception) -> Dict[str, Any]:
    return {"id": item["id"], "category": item.get("category", ""), "question": item["question"],
            "passed": False, "analytical_pass": False, "outcome": "not_run",
            "error": f"{type(exc).__name__}: {exc}", "latency_s": 0.0, "llm_calls": 0, "llm_tokens": 0}


def run_case_with_retries(item: Dict[str, Any], provider: Optional[str] = None, retries: int = 3,
                          backoff_s: float = 35.0, sleep: Callable[[float], None] = time.sleep,
                          runner: Optional[Callable[..., Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Run a case; on a service error wait, reset the circuit breakers and try again.

    The wait grows linearly (35 s, 70 s, ...): longer than the breaker's 30 s
    cooldown and than Gemini's usual per-minute retry delay.
    """
    from app.llm import reset_breakers
    runner = runner or run_case
    row: Dict[str, Any] = {}
    for attempt in range(retries + 1):
        try:
            row = runner(item, provider)
        except Exception as exc:  # an exception is a case that did not run, never a crashed run
            row = _error_row(item, exc)
        row["attempts"] = attempt + 1
        if row_outcome(row) != "not_run" or attempt == retries:
            return row
        wait = backoff_s * (attempt + 1)
        reason = row.get("error_code") or row.get("error") or "an earlier turn of the conversation failed"
        print(f"      {item['id']}: {reason}; retrying in {wait:.0f}s "
              f"({attempt + 1}/{retries})", flush=True)
        sleep(wait)
        reset_breakers()
    return row


def load_previous(path: str, provider: Optional[str]) -> Dict[str, Dict[str, Any]]:
    """Finished rows of an earlier run, by case id, for --resume.

    Rows that did not run are dropped (they run again). A file from another
    provider, or from before run metadata existed, is not reused.
    """
    import json
    if not path or not os.path.exists(path):
        return {}
    with open(path) as f:
        report = json.load(f)
    meta = report.get("meta") or {}
    if "provider" not in meta or meta["provider"] != provider:
        print(f"Not resuming from {path}: it was written by provider {meta.get('provider', 'unknown')!r}, "
              f"this run uses {provider!r}. Starting fresh.", flush=True)
        return {}
    return {r["id"]: r for r in report.get("results") or [] if row_outcome(r) != "not_run"}


def run_golden(path: Optional[str] = None, provider: Optional[str] = None, ids: Optional[set] = None,
               verbose: bool = True, retries: int = 3, backoff_s: float = 35.0,
               stop_after_not_run: int = 3, previous: Optional[Dict[str, Dict[str, Any]]] = None,
               checkpoint: Optional[Callable[[Dict[str, Any]], None]] = None,
               sleep: Callable[[float], None] = time.sleep,
               runner: Optional[Callable[..., Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Run the golden set. ``previous`` rows are kept rather than re-run (resume).

    After ``stop_after_not_run`` consecutive cases fail to run even with retries
    (typically the daily quota), the run stops; the cases not reached are
    reported as not run so the report says the run is incomplete.
    """
    previous = previous or {}
    results: List[Dict[str, Any]] = []
    streak = 0
    stopped = False
    meta = {"provider": provider, "golden_file": os.path.abspath(path) if path else None}

    def report() -> Dict[str, Any]:
        return {"meta": {**meta, "stopped_early": stopped}, "summary": summarize(results), "results": results}

    for item in load(path):
        if ids and item["id"] not in ids:
            continue
        if item["id"] in previous:
            results.append(previous[item["id"]])
            continue
        if stopped:
            row = {"id": item["id"], "category": item.get("category", ""), "question": item["question"],
                   "passed": False, "analytical_pass": False, "outcome": "not_run",
                   "error": "not reached: run stopped early", "latency_s": 0.0, "llm_calls": 0, "llm_tokens": 0}
            results.append(row)
            continue
        row = run_case_with_retries(item, provider, retries, backoff_s, sleep, runner)
        results.append(row)
        streak = streak + 1 if row_outcome(row) == "not_run" else 0
        if stop_after_not_run and streak >= stop_after_not_run:
            stopped = True
            print(f"Stopping: {streak} cases in a row could not run (quota or service down). "
                  "Re-run later with --resume to finish.", flush=True)
        if verbose:
            mark = {"correct": "PASS", "not_run": "SKIP"}.get(row_outcome(row), "FAIL")
            print(f"[{mark}] {row['id']:<5} {row['category']:<17} {row_outcome(row):<14} "
                  f"{row.get('latency_s', 0):>6.1f}s class={row.get('classification')} "
                  f"rows={row.get('row_count')}/{row.get('expected_rows', '-')} "
                  f"{row.get('error_code') or row.get('error') or ''}", flush=True)
        if checkpoint:
            checkpoint(report())
    return report()

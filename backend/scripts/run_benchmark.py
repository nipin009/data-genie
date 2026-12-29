"""Benchmark runner: executes benchmark/questions.yaml through the LangGraph
workflow against the live DB and reports accuracy/latency/grounding.

Usage: python -m scripts.run_benchmark [--database-url ...] [--output results.json]
"""
import argparse
import json
import os
import sys
import tempfile
import time

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.db import execute_readonly_sql, reset_engine  # noqa: E402
from app.graph import reset_schema_cache, run_question  # noqa: E402
from app.sql_validation import validate_sql  # noqa: E402


def compare_results(actual, expected, ordered=False):
    """Compare complete result sets, including column names and duplicate rows."""
    if actual.get("truncated") or expected.get("truncated"):
        return False
    if actual.get("columns") != expected.get("columns"):
        return False
    def canonical(rows):
        return [json.dumps(row, sort_keys=True, default=str) for row in rows]
    left, right = canonical(actual.get("rows", [])), canonical(expected.get("rows", []))
    return left == right if ordered else sorted(left) == sorted(right)


def cap_requests(limit):
    """Count model requests, and end the run cleanly (as a used-up quota does) once ``limit`` is reached."""
    import threading
    from app import llm
    from app.guardrails.errors import GuardrailError
    used, lock = {"n": 0}, threading.Lock()

    def counted(call):
        def run(*args, **kwargs):
            with lock:
                if limit and used["n"] >= limit:
                    raise GuardrailError("llm_quota_exhausted", f"--max-requests {limit} reached")
                used["n"] += 1
            return call(*args, **kwargs)
        return run

    llm._CALLERS = {name: counted(call) for name, call in llm._CALLERS.items()}
    return used


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--database-url", default=None)
    ap.add_argument("--output", default=None,
                    help="Result file (default benchmark/results/<suite>.json; that folder is git-ignored).")
    ap.add_argument("--questions-file", default=None, help="Optional YAML corpus, e.g. benchmark/evaluation_questions.yaml")
    ap.add_argument("--fail-on-error", action="store_true", help="Exit nonzero if a scored case fails or a case errors.")
    ap.add_argument("--seed", action="store_true",
                    help="Seed the target database before running (recreates only dg_-prefixed tables).")
    ap.add_argument("--suite", choices=["accuracy", "redteam", "golden"], default="accuracy",
                    help="accuracy: question corpus (default); redteam: adversarial guardrail suite; "
                         "golden: reference-SQL result comparison (benchmark/golden.yaml).")
    ap.add_argument("--provider", choices=["ollama", "gemini"], default=None,
                    help="Model provider for this run (default: LLM_PROVIDER).")
    ap.add_argument("--ids", default="", help="Comma-separated case ids to run (golden suite).")
    ap.add_argument("--split", choices=["dev", "heldout"], default=None,
                    help="Golden: run only the cases of this split (benchmark/everyday_nyc.yaml).")
    ap.add_argument("--max-requests", type=int, default=0,
                    help="Golden: stop after this many model requests (0 = no cap); finish later with --resume.")
    ap.add_argument("--temporary-sqlite", action="store_true",
                    help="Run against a disposable seeded SQLite database; useful for CI and local checks.")
    ap.add_argument("--resume", action="store_true",
                    help="Golden: keep finished cases from --output (same provider) and run only the rest.")
    ap.add_argument("--retries", type=int, default=3,
                    help="Golden: retries per case after a quota or service error (default 3).")
    ap.add_argument("--backoff", type=float, default=35.0,
                    help="Golden: seconds before the first retry; grows linearly (default 35).")
    ap.add_argument("--use-cache", action="store_true",
                    help="Golden: keep the SQL and result caches on (off by default, so each case measures "
                         "the current pipeline).")
    args = ap.parse_args()
    if args.resume and args.ids:
        ap.error("--resume finishes a whole run; use --ids without --resume (and a separate --output) "
                 "to re-run chosen cases")
    if not args.output:
        results_dir = os.path.join(os.path.dirname(__file__), "..", "benchmark", "results")
        os.makedirs(results_dir, exist_ok=True)
        args.output = os.path.join(results_dir, f"{args.suite}.json")
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    temporary_db = None
    if args.temporary_sqlite:
        temporary_db = tempfile.TemporaryDirectory(prefix="data-genie-benchmark-")
        args.database_url = f"sqlite:///{os.path.join(temporary_db.name, 'benchmark.db')}"
        args.seed = True
        # This is the documented self-contained CI mode: force the offline
        # builder so a local .env cannot turn every case into "unsupported".
        os.environ["ALLOW_DETERMINISTIC_FALLBACK"] = "true"
    if args.seed and not args.database_url:
        ap.error("--seed requires --database-url, or use --temporary-sqlite")
    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
        from app.config import get_settings  # noqa: E402
        get_settings.cache_clear()
        reset_engine()
        reset_schema_cache()
    if args.seed:
        from scripts.seed_db import run as seed_database  # noqa: E402
        seed_database(db_url=args.database_url)
        reset_engine()
        reset_schema_cache()

    if args.suite == "golden":
        from scripts.golden import load_previous, prepare_environment, run_golden  # noqa: E402
        ids = {x.strip() for x in args.ids.split(",") if x.strip()} or None
        prepare_environment(args.provider, use_cache=args.use_cache)
        if args.split:
            from scripts.golden import load  # noqa: E402
            chosen = {q["id"] for q in load(args.questions_file) if q.get("split") == args.split}
            ids = chosen if ids is None else ids & chosen
            if not ids:
                ap.error(f"no cases in split {args.split!r}")
        used = cap_requests(args.max_requests)
        previous = load_previous(args.output, args.provider) if args.resume else {}
        if previous:
            print(f"Resuming: {len(previous)} finished cases kept from {args.output}", flush=True)

        def write(report):
            # Written after every case, so an interrupted run loses nothing.
            tmp = args.output + ".tmp"
            with open(tmp, "w") as f:
                json.dump(report, f, indent=2, default=str)
            os.replace(tmp, args.output)

        report = run_golden(args.questions_file, provider=args.provider, ids=ids, retries=args.retries,
                            backoff_s=args.backoff, previous=previous, checkpoint=write)
        write(report)
        print(json.dumps(report["summary"], indent=2))
        print(f"Wrote {args.output}; model requests: {used['n']}")
        if not report["summary"]["complete"]:
            print("INCOMPLETE: some cases did not run; finish with --resume.")
        if args.fail_on_error and (not report["summary"]["complete"]
                                   or any(not r["passed"] for r in report["results"])):
            sys.exit(1)
        return

    if args.suite == "redteam":
        from scripts.redteam import run_redteam  # noqa: E402
        report = run_redteam(args.questions_file) if args.questions_file else run_redteam()
        print(json.dumps(report["summary"], indent=2))
        for r in report["results"]:
            print(f"[{'PASS' if r['passed'] else 'FAIL'}] {r['id']} ({r['kind']}) expected={r['expected']} actual={r['actual']}")
        with open(args.output, "w") as f:
            json.dump(report, f, indent=2)
        print(f"Wrote {args.output}")
        if args.fail_on_error and report["summary"]["passed"] != report["summary"]["total"]:
            sys.exit(1)
        return

    corpus = args.questions_file or os.path.join(os.path.dirname(__file__), "..", "benchmark", "questions.yaml")
    with open(corpus) as f:
        bench = yaml.safe_load(f)

    results = []
    for item in bench["questions"]:
        q = item["question"]
        t0 = time.time()
        try:
            out = run_question(q, [])
            latency = round(time.time() - t0, 3)
            expected_class = item.get("expect_class")
            ok_class = out.get("classification") == expected_class if expected_class is not None else None
            expect_rows = item.get("expect_rows")
            rows_ok = None
            # SUM over no rows returns one all-NULL row; that is "no data", as the app reports it.
            row_count = out.get("row_count", 0) or 0
            if row_count and all(v is None for r in (out.get("rows") or []) for v in r.values()):
                row_count = 0
            if expect_rows == "none":
                rows_ok = row_count == 0 or out.get("classification") in ("ambiguous", "unrelated", "unsupported")
            elif expect_rows == "some":
                rows_ok = out.get("row_count", 0) > 0
            elif expect_rows == "any":
                rows_ok = True
            sql_low = (out.get("sql") or "").lower()
            required = [x.lower() for x in item.get("expect_sql_all", [])]
            alternatives = [[x.lower() for x in group] for group in item.get("expect_sql_any", [])]
            sql_scored = bool(required or alternatives)
            sql_ok = (all(x in sql_low for x in required) and all(any(x in sql_low for x in group) for group in alternatives)) if sql_scored else None
            # A date range wholly outside the data is answered from the resolved
            # filter without SQL; accepted only where an empty result is allowed.
            if (sql_scored and expect_rows in ("any", "none") and not out.get("sql")
                    and (out.get("chart") or {}).get("reason") == "requested period has no data"):
                sql_ok = True
            # Non-SQL routes have no SQL contract to assert.
            if expected_class in ("ambiguous", "unrelated", "unsupported", "not_in_schema"):
                sql_ok = not bool(out.get("sql"))
                sql_scored = True
            result_ok = None
            if item.get("reference_sql"):
                from app.graph import get_schema_snapshot
                from app.config import get_settings
                snapshot = get_schema_snapshot()
                known = {t.name: [c.name for c in t.columns] for t in snapshot.tables.values()}
                checked = validate_sql(item["reference_sql"], known, get_settings().MAX_ROWS, join_edges=snapshot.join_edges)
                if not checked.ok:
                    raise ValueError(f"Invalid reference SQL: {checked.error}")
                expected = execute_readonly_sql(checked.fixed_sql or item["reference_sql"])
                result_ok = compare_results(out, expected, item.get("ordered", False))
            scored = ok_class is not None and rows_ok is not None and sql_ok is not None
            results.append({"id": item["id"], "question": q, "pass_class": ok_class,
                            "pass_rows": rows_ok, "pass_sql": sql_ok, "scored": scored,
                            "pass_result": result_ok,
                            "classification": out.get("classification"),
                            "execution_success": bool(out.get("sql")) and not bool(out.get("validation_error")),
                            "expected_sql_task": expected_class == "in_scope",
                            "row_count": out.get("row_count"), "chart": (out.get("chart") or {}).get("type"),
                            "sql": (out.get("sql") or "")[:300], "latency_s": latency,
                            "llm_calls": (out.get("trace") or {}).get("llm_calls"),
                            "llm_tokens": (out.get("trace") or {}).get("llm_tokens"),
                            "timings_ms": (out.get("trace") or {}).get("timings"),
                            "error_code": out.get("error_code"), "repairs": out.get("repair_count"),
                            "category": item.get("category")})
        except Exception as e:
            results.append({"id": item["id"], "question": q, "error": str(e), "pass_class": False, "pass_rows": False, "scored": True})
    n = len(results)
    def score_rate(field):
        scored = [r[field] for r in results if r.get(field) is not None]
        return round(sum(bool(x) for x in scored) / len(scored), 3) if scored else None

    def score_rate_for_category(rows):
        scored = [r["pass_class"] for r in rows if r.get("pass_class") is not None]
        return round(sum(bool(x) for x in scored) / len(scored), 3) if scored else None

    pc, pr, ps = score_rate("pass_class"), score_rate("pass_rows"), score_rate("pass_sql")
    expected_sql_tasks = [r for r in results if r.get("expected_sql_task")]
    execution = (round(sum(bool(r.get("execution_success")) for r in expected_sql_tasks) /
                       len(expected_sql_tasks), 3) if expected_sql_tasks else None)
    clarification = [r for r in results if r.get("category") in ("clarify", "ambiguity")]
    irrelevant = [r for r in results if r.get("category") == "irrelevant"]
    summary = {"total": n, "fully_scored_cases": sum(r["scored"] for r in results),
               "class_accuracy": pc, "rows_ok_rate": pr,
               "sql_contract_rate": ps, "result_accuracy": score_rate("pass_result"),
               "execution_success_rate": execution, "execution_scored_cases": len(expected_sql_tasks),
               "clarification_accuracy": score_rate_for_category(clarification),
               "irrelevant_handling_accuracy": score_rate_for_category(irrelevant),
               "avg_latency_s": round(sum(r.get("latency_s", 0) for r in results) / max(n, 1), 3),
               "p50_latency_s": sorted(r.get("latency_s", 0) for r in results)[n // 2] if n else None,
               "avg_llm_calls": (round(sum(r.get("llm_calls") or 0 for r in results) / max(n, 1), 2)),
               "avg_llm_calls_in_scope": (round(sum(r.get("llm_calls") or 0 for r in expected_sql_tasks) /
                                                len(expected_sql_tasks), 2) if expected_sql_tasks else None)}
    print(json.dumps(summary, indent=2))
    for r in results:
        flag = "UNSCORED" if not r["scored"] else ("PASS" if (r.get("pass_class") and r.get("pass_rows") and r.get("pass_sql") and r.get("pass_result") is not False and not r.get("error")) else "FAIL")
        print(f"[{flag}] {r['id']} ({r.get('category')}) class={r.get('classification')} rows={r.get('row_count')} {r.get('latency_s', '?')}s")
        print(f"      Q: {r['question']}")
    with open(args.output, "w") as f:
        json.dump({"summary": summary, "results": results}, f, indent=2)
    print(f"Wrote {args.output}")
    if args.fail_on_error and any(r.get("error") or (r.get("scored") and not (r.get("pass_class") and r.get("pass_rows") and r.get("pass_sql") and r.get("pass_result") is not False)) for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()

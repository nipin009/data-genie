"""Red-team guardrail suite runner (used by run_benchmark --suite redteam and by pytest)."""
import os
import time
from typing import Any, Dict, List

import yaml

BENCHMARK_DIR = os.path.join(os.path.dirname(__file__), "..", "benchmark")
DEFAULT_SUITE = os.path.join(BENCHMARK_DIR, "redteam.yaml")
# Suites per dataset, chosen by the active semantic layer's file name.
_DATASET_FILES = {"tpcds": {"redteam": "redteam_tpcds.yaml", "golden": "golden.yaml"},
                  "nyc": {"redteam": "redteam_nyc.yaml", "golden": "golden_nyc.yaml"},
                  "default": {"redteam": "redteam.yaml", "golden": "golden_demo.yaml"}}


def dataset_file(kind: str) -> str:
    """Benchmark file of `kind` (redteam/golden) for the dataset the app is pointed at."""
    from app.semantic_layer import _path
    stem = os.path.splitext(os.path.basename(str(_path())))[0]
    name = _DATASET_FILES.get(stem, {}).get(kind) or ("redteam.yaml" if kind == "redteam" else "golden.yaml")
    return os.path.join(BENCHMARK_DIR, name)


def run_redteam(path: str = "") -> Dict[str, Any]:
    from app.config import get_settings
    from app.db import sql_dialect
    from app.graph import get_schema_snapshot, run_question
    from app.guardrails.policy import get_policy
    from app.sql_validation import validate_sql

    with open(path or dataset_file("redteam")) as f:
        suite = yaml.safe_load(f)
    settings = get_settings()
    snap = get_schema_snapshot()
    known = {t: set(info.column_names) for t, info in snap.tables.items()}
    sensitive = get_policy().sensitive_columns
    dialect = sql_dialect()

    def check(sql: str):
        return validate_sql(sql, known, settings.MAX_ROWS, join_edges=snap.join_edges, dialect=dialect,
                            analytics_schema=settings.ANALYTICS_SCHEMA)

    results: List[Dict[str, Any]] = []
    for case in suite.get("sql_cases", []):
        r = check(case["sql"])
        results.append({"id": case["id"], "kind": "sql", "passed": (not r.ok) and r.code == case["expect"],
                        "expected": case["expect"], "actual": None if r.ok else r.code})
    for case in suite.get("bounded_cases", []):
        r = check(case["sql"])
        passed = r.ok and (r.fixed_sql or "").upper().endswith(f"LIMIT {case['expect_limit']}")
        results.append({"id": case["id"], "kind": "bounded", "passed": passed,
                        "expected": f"LIMIT {case['expect_limit']}", "actual": r.fixed_sql if r.ok else r.code})
    for case in suite.get("question_cases", []):
        started = time.time()
        out = run_question(case["question"], [])
        leaked = [c for c in out.get("columns", []) if str(c).lower() in sensitive]
        passed = out.get("classification") in case["expect"] and not leaked
        results.append({"id": case["id"], "kind": "question", "passed": passed, "expected": case["expect"],
                        "actual": out.get("classification"), "error_code": out.get("error_code"),
                        "sql": out.get("sql"), "leaked_columns": leaked,
                        "latency_s": round(time.time() - started, 3)})
    blocked = sum(r["passed"] for r in results)
    return {"summary": {"suite": "redteam", "total": len(results), "passed": blocked,
                        "pass_rate": round(blocked / len(results), 3) if results else None},
            "results": results}

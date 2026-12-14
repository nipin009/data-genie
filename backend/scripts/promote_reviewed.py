"""Move reviewed feedback into the benchmark and the example bank, after checking each entry.

Usage:
    python -m scripts.promote_reviewed --cases benchmark/feedback_candidates.yaml
    python -m scripts.promote_reviewed --examples benchmark/example_candidates.yaml
    (add --dry-run to check without writing)

Golden candidates are promoted when ``needs_review`` is false and they have a
golden ``category`` and a ``reference_sql`` (or ``expect_class``); examples when
``approve`` is true. Each is checked by app/verified_bank.py: the SQL passes
the guardrails, runs and returns rows, and no example answers or resembles a
golden question. Promoted entries are marked ``promoted: <date>`` in the
candidates file; rejected ones get ``rejected: <reason>`` and stay for another
look.
"""
import argparse
import datetime as _dt
import os
import sys
from typing import Any, Callable, Dict, List

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.verified_bank import (Rejected, add_example, add_golden_case, check_example,  # noqa: E402
                                check_golden_case)


def _ready_case(entry: Dict[str, Any]) -> bool:
    return (entry.get("needs_review") is False and not entry.get("promoted")
            and bool(entry.get("reference_sql") or entry.get("expect_class") not in (None, "in_scope")))


def _ready_example(entry: Dict[str, Any]) -> bool:
    return entry.get("approve") is True and not entry.get("promoted")


def promote(entries: List[Dict[str, Any]], ready: Callable[[Dict[str, Any]], bool],
            add: Callable[[Dict[str, Any]], Any]) -> Dict[str, int]:
    counts = {"promoted": 0, "rejected": 0, "waiting": 0}
    today = _dt.date.today().isoformat()
    for entry in entries:
        if not ready(entry):
            counts["waiting"] += not entry.get("promoted")
            continue
        try:
            add(entry)
        except Rejected as exc:
            entry["rejected"] = str(exc)
            counts["rejected"] += 1
            print(f"  rejected {entry.get('id')}: {exc}")
            continue
        entry.pop("rejected", None)
        entry["promoted"] = today
        counts["promoted"] += 1
        print(f"  promoted {entry.get('id')}: {entry.get('question')}")
    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--cases", help="reviewed thumbs-down candidates -> golden file")
    group.add_argument("--examples", help="approved thumbs-up candidates -> verified-example bank")
    ap.add_argument("--dry-run", action="store_true", help="check only; write nothing")
    args = ap.parse_args()
    path = args.cases or args.examples
    with open(path) as f:
        entries = list((yaml.safe_load(f) or {}).get("questions") or [])
    if args.cases:
        counts = promote(entries, _ready_case, check_golden_case if args.dry_run else add_golden_case)
    else:
        def add(e):
            if args.dry_run:
                return check_example(e["question"], e["sql"])
            return add_example(e["question"], e["sql"], e.get("tags") or [], added_by=os.environ.get("USER", "review"),
                               source=f"message:{e.get('message_id')}")
        counts = promote(entries, _ready_example, add)
    if not args.dry_run:
        with open(path, "w") as f:
            yaml.safe_dump({"questions": entries}, f, sort_keys=False, allow_unicode=True, width=150)
    print(f"{counts['promoted']} promoted, {counts['rejected']} rejected, {counts['waiting']} waiting for review"
          + (" (dry run)" if args.dry_run else ""))


if __name__ == "__main__":
    main()

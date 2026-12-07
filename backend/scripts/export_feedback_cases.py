"""Export thumbs-down answers as candidate benchmark cases for human review.

Usage: python -m scripts.export_feedback_cases --output benchmark/feedback_candidates.yaml

Weekly triage (PRODUCTION_READINESS.md, Phase 3.4; see docs/RUNBOOKS.md):
each candidate is marked needs_review: true. A reviewer confirms the answer was
wrong, sets `category` to a golden stratum (simple, join, time, ranking,
multi_turn, ambiguous, out_of_scope, permission_denied), writes a reviewed
read-only reference_sql (or expect_class for non-answerable cases), removes
needs_review, and moves the case into benchmark/golden.yaml. From then on the
release gate keeps that failure from coming back. Cases still marked
needs_review are skipped by the golden runner.
"""
import argparse
import os
import sys

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.conversation_store import negative_feedback_cases  # noqa: E402


def build_candidates(limit: int = 200):
    candidates = []
    for i, case in enumerate(negative_feedback_cases(limit), start=1):
        if not case.get("question"):
            continue
        candidates.append({
            "id": f"FB{i}",
            "category": "feedback",
            "question": case["question"],
            "expect_class": case.get("classification") or "in_scope",
            "needs_review": True,
            "user_comment": case.get("comment"),
            "observed_sql": case.get("sql"),
            "observed_row_count": case.get("row_count"),
            "reference_sql": None,
        })
    return candidates


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default="benchmark/feedback_candidates.yaml")
    ap.add_argument("--limit", type=int, default=200)
    args = ap.parse_args()
    candidates = build_candidates(args.limit)
    with open(args.output, "w") as f:
        yaml.safe_dump({"questions": candidates}, f, sort_keys=False, allow_unicode=True)
    print(f"Wrote {len(candidates)} candidate cases to {args.output}")


if __name__ == "__main__":
    main()

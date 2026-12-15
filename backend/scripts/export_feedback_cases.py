"""Export rated answers for human review: thumbs-down -> golden candidates, thumbs-up -> example candidates.

Usage:
    python -m scripts.export_feedback_cases                    # 👎 -> benchmark/feedback_candidates.yaml
    python -m scripts.export_feedback_cases --rating up        # 👍 -> benchmark/example_candidates.yaml

Re-running merges into the same file: ids are stable (FB-/EX- plus the message
id), reviewers' edits are kept, and questions already in the golden file are
skipped. Then:

- Golden candidates (weekly triage, docs/RUNBOOKS.md): confirm the answer was
  wrong, set ``category`` to a golden stratum, write a reviewed read-only
  ``reference_sql`` (``suggested_reference_sql`` is the other reading the app
  found, when its candidates disagreed: check it, never copy it blindly) or
  ``expect_class`` for non-answerable cases, and set ``needs_review: false``.
- Example candidates: check the question and SQL, set ``approve: true``.

``python -m scripts.promote_reviewed`` then checks and moves the reviewed
entries: golden cases into the golden file (the release gate keeps the failure
from coming back), examples into the verified-example bank.
"""
import argparse
import os
import sys
from typing import Any, Dict, List

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.conversation_store import feedback_cases  # noqa: E402

DEFAULTS = {"down": "benchmark/feedback_candidates.yaml", "up": "benchmark/example_candidates.yaml"}


def _norm(question: str) -> str:
    return " ".join(str(question or "").lower().split())


def build_candidates(rating: str = "down", limit: int = 200, golden_questions=()) -> List[Dict[str, Any]]:
    known = {_norm(q) for q in golden_questions}
    out: List[Dict[str, Any]] = []
    seen = set()
    for case in feedback_cases(rating, limit):
        question = case.get("question")
        if not question or _norm(question) in known or _norm(question) in seen:
            continue
        seen.add(_norm(question))
        mid = str(case["message_id"])[:8]
        if rating == "down":
            out.append({
                "id": f"FB-{mid}", "category": "feedback", "question": question,
                "expect_class": case.get("classification") or "in_scope", "needs_review": True,
                "user_comment": case.get("comment"), "observed_sql": case.get("sql"),
                "observed_row_count": case.get("row_count"), "observed_source": case.get("answer_source"),
                "observed_assumptions": case.get("assumptions") or [],
                "suggested_reference_sql": case.get("alternative_sql"), "reference_sql": None,
            })
        elif case.get("sql") and case.get("classification") in (None, "in_scope"):
            out.append({"id": f"EX-{mid}", "question": question, "sql": case["sql"], "tags": [], "approve": False,
                        "message_id": case["message_id"], "answer_source": case.get("answer_source")})
    return out


def merge(existing: List[Dict[str, Any]], fresh: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Existing entries (with reviewers' edits) first, then new ids."""
    ids = {e.get("id") for e in existing}
    return list(existing) + [c for c in fresh if c["id"] not in ids]


def main() -> None:
    from scripts.redteam import dataset_file
    ap = argparse.ArgumentParser()
    ap.add_argument("--rating", choices=["down", "up"], default="down")
    ap.add_argument("--output", default="")
    ap.add_argument("--limit", type=int, default=200)
    args = ap.parse_args()
    output = args.output or DEFAULTS[args.rating]
    golden = dataset_file("golden")
    with open(golden) as f:
        golden_questions = [c.get("question") for c in (yaml.safe_load(f) or {}).get("questions") or []]
    existing: List[Dict[str, Any]] = []
    if os.path.exists(output):
        with open(output) as f:
            existing = list((yaml.safe_load(f) or {}).get("questions") or [])
    fresh = build_candidates(args.rating, args.limit, golden_questions)
    merged = merge(existing, fresh)
    with open(output, "w") as f:
        yaml.safe_dump({"questions": merged}, f, sort_keys=False, allow_unicode=True, width=150)
    print(f"{len(merged) - len(existing)} new, {len(merged)} total candidates in {output}")


if __name__ == "__main__":
    main()

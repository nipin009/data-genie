"""Paired comparison of two golden runs: did a change help, hurt, or neither?

    python -m scripts.compare_runs benchmark/results/before.json benchmark/results/after.json

Compares only cases that ran in both files. Reports the cases that flipped
each way and the two-sided exact McNemar p-value on those flips. With ~60
cases, a few points of accuracy difference is usually noise: look at the flips
and the p-value, not at the two percentages.
"""
import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from scripts.golden import row_outcome  # noqa: E402


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value for b and c discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def compare(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    a = {r["id"]: r for r in before.get("results") or []}
    b = {r["id"]: r for r in after.get("results") or []}
    paired = [i for i in a if i in b and row_outcome(a[i]) != "not_run" and row_outcome(b[i]) != "not_run"]
    fixed: List[str] = [i for i in paired if row_outcome(a[i]) != "correct" and row_outcome(b[i]) == "correct"]
    broken: List[str] = [i for i in paired if row_outcome(a[i]) == "correct" and row_outcome(b[i]) != "correct"]
    n = len(paired)

    def acc(rows: Dict[str, Any]) -> float:
        return round(sum(row_outcome(rows[i]) == "correct" for i in paired) / n, 3) if n else 0.0

    return {"paired_cases": n, "before_accuracy": acc(a), "after_accuracy": acc(b),
            "fixed": fixed, "broken": broken, "p_value": round(mcnemar_exact(len(fixed), len(broken)), 4),
            "unpaired": sorted((set(a) | set(b)) - set(paired))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("before")
    ap.add_argument("after")
    args = ap.parse_args()
    with open(args.before) as f:
        before = json.load(f)
    with open(args.after) as f:
        after = json.load(f)
    result = compare(before, after)
    print(json.dumps(result, indent=2))
    verdict = ("significant at 0.05" if result["p_value"] < 0.05 else "not significant: could be noise")
    print(f"\n{len(result['fixed'])} fixed, {len(result['broken'])} broken over {result['paired_cases']} "
          f"paired cases; McNemar p={result['p_value']} ({verdict}).")


if __name__ == "__main__":
    main()

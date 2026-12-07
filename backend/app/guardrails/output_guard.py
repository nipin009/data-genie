"""Checks applied to query results and generated answers before they leave the API."""
import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from .policy import get_policy

_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
_COUNT_COLUMN = re.compile(r"(count|^n$|_n$|^num_|_cnt$|customers$|orders$)", re.I)


def restricted_result_columns(columns: Sequence[str]) -> List[str]:
    """Result columns whose names are on the sensitive list (defense in depth)."""
    sensitive = get_policy().sensitive_columns
    return [c for c in columns if str(c).lower() in sensitive]


def _numbers(text: str) -> List[float]:
    out = []
    for raw in _NUMBER.findall(text or ""):
        try:
            out.append(float(raw.replace(",", "")))
        except ValueError:
            continue
    return out


def _row_numbers(rows: Iterable[Dict[str, Any]]) -> List[float]:
    values: List[float] = []
    for row in rows:
        for value in row.values():
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                values.append(float(value))
            elif isinstance(value, str):
                values.extend(_numbers(value))
    return values


def ungrounded_numbers(answer: str, question: str, columns: Sequence[str], rows: Sequence[Dict[str, Any]]) -> List[float]:
    """Numbers in an LLM summary that appear in neither the rows nor the question.

    Small integers (<= 12) are ignored: they are usually ranks, months or
    counts of items listed. Values match within rounding, including
    percentages of fractional values.
    """
    allowed = _row_numbers(rows) + _numbers(question) + [float(len(rows))]
    allowed += [v * 100 for v in allowed if abs(v) <= 1]
    missing = []
    for number in _numbers(answer):
        if abs(number) <= 12 and float(number).is_integer():
            continue
        tolerance = max(0.51 if float(number).is_integer() else 0.005, abs(number) * 0.005)
        if not any(abs(number - value) <= tolerance for value in allowed):
            missing.append(number)
    return missing


def suppress_small_cells(columns: Sequence[str], rows: List[Dict[str, Any]], min_count: int) -> Tuple[List[Dict[str, Any]], int]:
    """Drop person-level groups whose count is below ``min_count``.

    Applies only when a result is keyed by a person-level or identifying column
    and carries a count-like column. Returns (rows, suppressed_row_count).
    """
    if min_count <= 0 or not rows:
        return rows, 0
    policy = get_policy()
    identifying = policy.person_level_columns | policy.direct_identifier_columns
    if not any(str(c).lower() in identifying for c in columns):
        return rows, 0
    count_columns = [c for c in columns if _COUNT_COLUMN.search(str(c)) and all(
        isinstance(r.get(c), int) and not isinstance(r.get(c), bool) for r in rows)]
    if not count_columns:
        return rows, 0
    kept = [r for r in rows if all(r[c] >= min_count for c in count_columns)]
    return kept, len(rows) - len(kept)

"""Checks applied to query results and generated answers before they leave the API."""
import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from .policy import get_policy

_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
# "635k", "1.2 million"; and "per 100,000 residents", which names a unit and is no figure of its own.
_SCALE = re.compile(r"(?:([km])|\s?(thousand|million|billion|bn))\b", re.I)
_TIMES = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}
_PER = re.compile(r"\b(?:per|every|each|por|por cada|pro|har)\s+$", re.I)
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


def written_numbers(text: str) -> List[Tuple[float, float]]:
    """(number, how far off its source may be) for each number in a text.

    A number is held to the digits it is written with: 18,354.33 must be that figure, while 18,400 may stand for
    18,396. Never more than 0.5% off, and always at least ordinary rounding.
    """
    out = []
    text = text or ""
    for match in _NUMBER.finditer(text):
        raw, scale = match.group(0), _SCALE.match(text, match.end())
        times = _TIMES[(scale.group(1) or scale.group(2)).lower()] if scale else 1.0
        plain = raw.replace(",", "").lstrip("-")
        whole, _, decimals = plain.partition(".")
        try:
            number = float(raw.replace(",", ""))
        except ValueError:
            continue
        unit = 10.0 ** -len(decimals) if decimals else 10.0 ** (len(whole) - len(whole.rstrip("0")))
        if _PER.search(text[:match.start()]) and re.fullmatch(r"10+", plain):
            continue
        rounding = 0.51 if number.is_integer() else 0.51 * unit
        out.append((number * times, max(rounding, min(unit, abs(number) * 0.005)) * times))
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
    counts of items listed. Values match within the rounding they are
    written with, including percentages of fractional values.
    """
    allowed = _row_numbers(rows) + _numbers(question) + [float(len(rows))]
    allowed += [v * 100 for v in allowed if abs(v) <= 1]
    missing = []
    for number, tolerance in written_numbers(answer):
        if abs(number) <= 12 and float(number).is_integer():
            continue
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

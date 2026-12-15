"""Verified question -> SQL examples from the semantic layer.

Examples live in the deployment's semantic layer file, and each one is checked
against the SQL policy when the layer is applied to the schema snapshot; a
failing example is never shown to the generator.

Two uses:
- few-shot context: the examples whose question *skeleton* (years, numbers and
  month names masked) is closest to the user's question;
- trusted answers: a question that says exactly what a verified example says,
  apart from the year, is answered with that example's SQL (the year swapped)
  instead of generating new SQL. The SQL still goes through validation.
"""
import math
import re
from typing import Dict, List, Optional, Tuple

from .semantic_layer import ExampleSpec

SqlExample = ExampleSpec

_TOKEN = re.compile(r"[a-z0-9]+")
_YEAR = re.compile(r"^(19|20)\d{2}$")
_NUMBER = re.compile(r"^\d+$")
_MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec"}
# Words that do not change what is asked: "show me store revenue by year" and
# "store revenue by year" are the same request.
_FILLER = {"a", "an", "the", "me", "us", "show", "give", "list", "tell", "please", "what", "whats", "was", "is", "are",
           "were", "can", "you", "i", "would", "like", "to", "see", "get", "find", "our", "we", "s"}


def _tokens(text: str) -> List[str]:
    return _TOKEN.findall((text or "").lower())


def skeleton(text: str) -> List[str]:
    """Question tokens with years, other numbers and month names masked."""
    out = []
    for tok in _tokens(text):
        if _YEAR.match(tok):
            out.append("<year>")
        elif _NUMBER.match(tok):
            out.append("<num>")
        elif tok in _MONTHS:
            out.append("<month>")
        else:
            out.append(tok)
    return out


def _content(tokens: List[str]) -> List[str]:
    return [t for t in tokens if t not in _FILLER]


def _examples() -> List[ExampleSpec]:
    from .semantic_layer import get_layer
    return get_layer().active_examples()


def question_similarity(a: str, b: str) -> float:
    """Cosine of the content words, years, numbers and months masked (0..1)."""
    x, y = set(_content(skeleton(a))), set(_content(skeleton(b)))
    return len(x & y) / math.sqrt(len(x) * len(y)) if x and y else 0.0


def _similarity(question: str, example: ExampleSpec) -> float:
    q, e = set(_content(skeleton(question))), set(_content(skeleton(example.question)))
    if not q or not e:
        return 0.0
    overlap = len(q & e) / math.sqrt(len(q) * len(e))
    tokens = set(_tokens(question))
    tag_bonus = 0.1 * sum(1 for tag in example.tags if set(_tokens(tag)) <= tokens)
    return overlap + tag_bonus


def retrieve_examples(question: str, limit: int = 3, min_score: float = 0.3) -> List[ExampleSpec]:
    scored = [(_similarity(question, e), e) for e in _examples()]
    ranked = sorted((item for item in scored if item[0] >= min_score), key=lambda item: item[0], reverse=True)
    return [e for _, e in ranked[:limit]]


def examples_context(question: str) -> str:
    found = retrieve_examples(question)
    if not found:
        return ""
    return "QUESTION→SQL EXAMPLES (adapt only with retrieved tables/columns):\n" + "\n".join(
        f"- Q: {e.question}\n  SQL: {e.sql}" for e in found)


def _literals(text: str) -> Tuple[List[str], List[str], List[str]]:
    toks = _tokens(text)
    return ([t for t in toks if _YEAR.match(t)], [t for t in toks if _NUMBER.match(t) and not _YEAR.match(t)],
            [t for t in toks if t in _MONTHS])


def _swap_years(sql: str, mapping: Dict[str, str]) -> Optional[str]:
    changed = {old: new for old, new in mapping.items() if old != new}
    if not changed:
        return sql
    if any(not re.search(rf"(?<!\d){old}(?!\d)", sql) for old in changed):
        return None  # the year is not written literally in the SQL: do not guess
    return re.sub(r"(?<!\d)(19|20)\d{2}(?!\d)", lambda m: changed.get(m.group(0), m.group(0)), sql)


def trusted_answer(question: str, examples: Optional[List[ExampleSpec]] = None
                   ) -> Optional[Tuple[ExampleSpec, str]]:
    """(example, SQL) when the question asks exactly what a verified example asks.

    The content words must be identical and in the same order; numbers (a
    Top-N) and month names must be identical; only years may differ, and then
    only when each year is written literally in the example SQL.
    """
    wanted = _content(skeleton(question))
    if not wanted:
        return None
    q_years, q_numbers, q_months = _literals(question)
    for example in (_examples() if examples is None else examples):
        if _content(skeleton(example.question)) != wanted:
            continue
        e_years, e_numbers, e_months = _literals(example.question)
        if q_numbers != e_numbers or q_months != e_months or len(q_years) != len(e_years):
            continue
        mapping: Dict[str, str] = {}
        if any(mapping.setdefault(old, new) != new for old, new in zip(e_years, q_years)):
            continue  # one example year would need two different replacements
        if len(set(mapping.values())) != len(mapping):
            continue  # two different example years would collapse into one (2001 vs 2000 -> 2001 vs 2001)
        sql = _swap_years(example.sql, mapping)
        if sql is not None:
            return example, sql
    return None

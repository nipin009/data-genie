"""Several SQL candidates for one question: compare their results and pick one.

Candidates come from different sources (a verified example, the governed
compiler, the model). Each is validated and run; the results are compared the
way the golden benchmark compares an answer with its reference. The largest
group of agreeing candidates wins, then source priority (verified > compiled >
generated), then a non-empty result over an empty one.

When candidates disagree, ``describe_difference`` names the difference in
reading (which sales channels, which filters, which grouping), read from the
SQL itself, so the person can see the other interpretation. No model call.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import sqlglot
import sqlglot.expressions as exp

from .result_compare import results_match

PRIORITY = {"verified": 0, "compiled": 1, "generated": 2}


@dataclass
class Candidate:
    sql: str
    source: str  # verified | compiled | generated
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    error_code: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def ran(self) -> bool:
        return self.result is not None


def agree(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Same rows, allowing either side an extra column (an id next to a name)."""
    if a.get("truncated") or b.get("truncated"):
        return False
    return results_match(a, b) or results_match(b, a)


@dataclass
class Selection:
    chosen: int  # index into the candidate list
    agree: Optional[bool]  # None when fewer than two candidates ran
    groups: List[List[int]]


def select(candidates: Sequence[Candidate]) -> Selection:
    """Pick the candidate to answer with. The list is in preference order (primary first)."""
    ran = [i for i, c in enumerate(candidates) if c.ran]
    if not ran:
        return Selection(0, None, [])
    groups: List[List[int]] = []
    for i in ran:
        for group in groups:
            if agree(candidates[group[0]].result, candidates[i].result):
                group.append(i)
                break
        else:
            groups.append([i])

    def rank(i: int) -> Tuple[int, int]:
        return PRIORITY.get(candidates[i].source, 9), i

    def group_rank(group: List[int]) -> Tuple[int, int, int, int]:
        best = min(group, key=rank)
        empty = 0 if (candidates[best].result or {}).get("rows") else 1
        return -len(group), rank(best)[0], empty, rank(best)[1]
    winner = min(groups, key=group_rank)
    chosen = min(winner, key=rank)
    return Selection(chosen, (len(groups) == 1) if len(ran) > 1 else None, groups)


# ---- reading the SQL -------------------------------------------------------------------
@dataclass
class Reading:
    tables: Set[str]
    filters: Set[str]
    groups: Set[str]
    limit: Optional[int]


def _parse(sql: str, dialect: str) -> Optional[exp.Expression]:
    try:
        return sqlglot.parse_one(sql, read=dialect)
    except Exception:
        return None


def read_sql(sql: str, dialect: str = "postgres") -> Optional[Reading]:
    tree = _parse(sql, dialect)
    if tree is None:
        return None
    tables = {t.name.lower() for t in tree.find_all(exp.Table) if t.name}
    filters: Set[str] = set()
    for where in tree.find_all(exp.Where):
        for cond in where.find_all(exp.EQ, exp.In, exp.Between, exp.GTE, exp.LTE, exp.GT, exp.LT, exp.NEQ):
            column = cond.this if isinstance(cond.this, exp.Column) else None
            literals = [lit for lit in cond.find_all(exp.Literal)]
            if column is None or not literals or any(isinstance(n, exp.Column) for n in cond.expressions or []):
                continue
            if isinstance(cond, (exp.EQ, exp.In)):
                values = ", ".join(sorted({lit.this for lit in literals}))
                filters.add(f"{column.name} = {values}")
            else:
                filters.add(f"{column.name} {cond.key} " + " and ".join(lit.this for lit in literals))
    groups: Set[str] = set()
    for group in tree.find_all(exp.Group):
        for e in group.expressions:
            for col in e.find_all(exp.Column):
                groups.add(col.name.lower())
    limit = None
    lim = tree.args.get("limit")
    if lim is not None and isinstance(lim.expression, exp.Literal) and lim.expression.is_int:
        limit = int(lim.expression.this)
    return Reading(tables, filters, groups, limit)


def _label(names: Iterable[str]) -> str:
    items = sorted(n.replace("_", " ") for n in names)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def describe_difference(chosen_sql: str, other_sql: str, facts: Iterable[str] = (),
                        dialect: str = "postgres") -> str:
    """How the other candidate read the question, compared with the chosen one; "" when no
    difference in reading is visible (then one of them is simply wrong)."""
    a, b = read_sql(chosen_sql, dialect), read_sql(other_sql, dialect)
    if a is None or b is None or not a.tables or not b.tables:
        return ""
    fact_set = {f.lower() for f in facts}
    parts: List[str] = []
    fa, fb = (a.tables & fact_set, b.tables & fact_set) if fact_set else (a.tables, b.tables)
    if fa != fb and fb:
        parts.append(f"uses {_label(fb)}" + (f" instead of {_label(fa)}" if fa else ""))
    added, dropped = sorted(b.filters - a.filters), sorted(a.filters - b.filters)
    if added:
        parts.append("filters on " + "; ".join(added))
    if dropped:
        parts.append("has no filter " + "; ".join(dropped))
    if a.groups != b.groups and b.groups and not (b.groups - a.groups) <= {g for g in b.groups if g.endswith("_sk")}:
        parts.append("groups by " + ", ".join(sorted(b.groups)))
    if a.limit != b.limit and (a.limit or 0) < 500 and (b.limit or 0) < 500:
        parts.append(f"keeps {b.limit} rows" if b.limit else "keeps all rows")
    return "; ".join(parts)

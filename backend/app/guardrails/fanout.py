"""Join fan-out check for aggregates.

``SELECT SUM(o.total_amount) FROM orders o JOIN order_items oi ON ...`` counts
every order once per line item, silently inflating the result. The query is
valid SQL, so only a semantic check catches it.

Rule: inside one SELECT, an aggregate (SUM/AVG, or COUNT without DISTINCT over
a column) whose columns all come from tables that have a *child* table also
joined in that SELECT is rejected, unless the child itself contributes to the
aggregate (a line-level calculation such as SUM(oi.quantity * p.unit_price)).
Parent/child comes from the reflected foreign keys:
edge = (child_table, child_col, parent_table, parent_col).
"""
from typing import Dict, Iterable, List, Optional, Set, Tuple

import sqlglot.expressions as exp

Edge = Tuple[str, str, str, str]


def _select_tables(select: exp.Select) -> Dict[str, str]:
    """alias (or name) -> table name, for base tables directly in this SELECT."""
    out: Dict[str, str] = {}
    sources: List[exp.Expression] = []
    frm = select.args.get("from")
    if frm is not None:
        sources.append(frm.this)
    for join in select.args.get("joins") or []:
        sources.append(join.this)
    for src in sources:
        if isinstance(src, exp.Table) and src.name:
            out[(src.alias_or_name or src.name).lower()] = src.name.lower()
    return out


def _children(edges: Iterable[Edge], tables: Set[str]) -> Dict[str, Set[str]]:
    """parent -> all (transitive) child tables present in ``tables``."""
    direct: Dict[str, Set[str]] = {}
    for child, _, parent, _ in edges:
        c, p = child.lower(), parent.lower()
        if c in tables and p in tables and c != p:
            direct.setdefault(p, set()).add(c)
    out: Dict[str, Set[str]] = {}
    for parent in tables:
        seen: Set[str] = set()
        stack = list(direct.get(parent, ()))
        while stack:
            t = stack.pop()
            if t not in seen:
                seen.add(t)
                stack.extend(direct.get(t, ()))
        out[parent] = seen
    return out


def _aggregates(select: exp.Select) -> List[exp.Expression]:
    found = []
    for agg in select.find_all(exp.Sum, exp.Avg, exp.Count):
        # Only aggregates that belong to this SELECT, not a nested subquery.
        if agg.find_ancestor(exp.Select) is not select:
            continue
        if isinstance(agg.this, exp.Distinct) or isinstance(agg.this, exp.Star):
            continue
        found.append(agg)
    return found


def _only_picks_rows(agg: exp.Expression, alias_map: Dict[str, str], describing: Set[str]) -> bool:
    """``SUM(CASE WHEN cal.year = 2025 THEN 1 ELSE 0 END)``: a row count split by period, borough or kind.

    The describing table only decides which rows count, none of its values is
    added up, so joining it to a fact repeats nothing. A condition on any other parent
    table is still checked: counting orders by status after joining their items
    does inflate.
    """
    case = agg.this
    if not describing or not isinstance(case, exp.Case) or case.this is not None:
        return False
    values = [branch.args.get("true") for branch in case.args.get("ifs") or []] + [case.args.get("default")]
    if any(v is not None and v.find(exp.Column) for v in values):
        return False
    columns = list(case.find_all(exp.Column))
    return bool(columns) and all(alias_map.get((c.table or "").lower()) in describing for c in columns)


def check_fanout(parsed: Optional[exp.Expression], edges: Iterable[Edge],
                 describing: Iterable[str] = ()) -> Optional[str]:
    """Return a repair hint when an aggregate is inflated by a one-to-many join.

    ``describing`` are the tables that only describe others (dates, places, kinds), if any.
    """
    if parsed is None:
        return None
    edges = list(edges or [])
    describing = {c.lower() for c in describing}
    for select in parsed.find_all(exp.Select):
        alias_map = _select_tables(select)
        tables = set(alias_map.values())
        if len(tables) < 2:
            continue
        children = _children(edges, tables)
        for agg in _aggregates(select):
            if _only_picks_rows(agg, alias_map, describing):
                continue
            agg_tables: Set[str] = set()
            unresolved = False
            for col in agg.find_all(exp.Column):
                qualifier = (col.table or "").lower()
                if not qualifier:
                    unresolved = True
                    break
                table = alias_map.get(qualifier)
                if table is None:
                    unresolved = True
                    break
                agg_tables.add(table)
            if unresolved or not agg_tables:
                continue
            # Child tables that duplicate every table the aggregate reads.
            common = set.intersection(*(children.get(t, set()) for t in agg_tables))
            inflating = common - agg_tables
            if inflating:
                child = sorted(inflating)[0]
                return (f"{agg.sql()} is inflated: joining {child} repeats each "
                        f"{'/'.join(sorted(agg_tables))} row once per {child} row. Aggregate at the "
                        f"{child} level instead, or remove the {child} join, or pre-aggregate in a subquery.")
    return None

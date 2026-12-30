"""Does a join repeat the rows that are being counted or added up?

``fanout`` knows the declared parent/child links. This check covers what links cannot tell: COUNT(*), joins to
subqueries and CTEs, and joins where both sides repeat (a zip code has many complaints and several neighborhoods).

Method: a source is *settled* by others when the join gives it at most one row for each of theirs, that is, when the
columns tied to them hold a key of it. A source that settles all the others is the *driver*: the joined rows are its
rows, each once. Without a driver every COUNT(*) and SUM is inflated; a SUM or AVG over a source that does not settle
the rest is inflated too.

Keys come from primary keys, GROUP BY and DISTINCT. Where these do not decide it, ``is_unique`` asks the database, so a
query is rejected for rows that do repeat, not for a key nobody declared. Anything not understood is let through.
"""
from dataclasses import dataclass, field
from typing import Callable, Dict, FrozenSet, List, Optional, Set, Tuple

import sqlglot.expressions as exp

Probe = Callable[[str], Optional[bool]]  # SQL that returns a row when values repeat -> True when none do
Column = Tuple[str, str]                 # (alias, column), lower case


@dataclass
class Table:
    columns: Set[str]
    key: Tuple[str, ...] = ()


@dataclass
class Source:
    node: exp.Expression
    name: str
    columns: Set[str]
    keys: List[FrozenSet[str]] = field(default_factory=list)
    derived: bool = False


@dataclass
class Finding:
    message: str
    inflated: bool  # False: each group is right, but one row can count in several groups


class _Unclear(Exception):
    """A shape this check does not understand."""


def _select(node: exp.Expression) -> exp.Select:
    while isinstance(node, (exp.Subquery, exp.Paren)):
        node = node.this
    if not isinstance(node, exp.Select):
        raise _Unclear
    return node


def _derived(node: exp.Expression, name: str) -> Source:
    select = _select(node)
    names = {e.alias_or_name.lower(): e.unalias() for e in select.expressions if e.alias_or_name}
    if len(names) != len(select.expressions) or any(isinstance(e, exp.Star) for e in names.values()):
        raise _Unclear
    keys: List[FrozenSet[str]] = []
    group = select.args.get("group")
    if group is not None and group.expressions:
        found = set()
        for item in group.expressions:
            if isinstance(item, exp.Literal) and item.is_int and 0 < int(item.this) <= len(select.expressions):
                found.add(select.expressions[int(item.this) - 1].alias_or_name.lower())
                continue
            out = next((n for n, e in names.items() if e == item or (isinstance(item, exp.Column) and not item.table
                                                                     and n == item.name.lower())), None)
            if out is None:
                found = None
                break
            found.add(out)
        if found is not None:
            keys.append(frozenset(found))
    elif group is None and any(e.find(exp.AggFunc) and not e.find(exp.Window) for e in names.values()):
        keys.append(frozenset())  # a single row
    if isinstance(select.args.get("distinct"), exp.Distinct) and not select.args["distinct"].args.get("on"):
        keys.append(frozenset(names))
    return Source(node, name, set(names), keys, derived=True)


class _Joins:
    """The sources of one SELECT and which of them settle which."""

    def __init__(self, select: exp.Select, tables: Dict[str, Table], ctes: Dict[str, exp.Expression],
                 is_unique: Optional[Probe], dialect: str) -> None:
        self.ctes, self.is_unique, self.dialect = ctes, is_unique, dialect
        self.sources: Dict[str, Source] = {}
        self.ties: List[Tuple[Column, FrozenSet[Column]]] = []  # this column is fixed once those are
        self.asked: Dict[Tuple[str, FrozenSet[str]], bool] = {}
        frm = select.args.get("from") or select.args.get("from_")
        if frm is None:
            return
        self._add(frm.this, tables)
        for join in select.args.get("joins") or []:
            before = list(self.sources)
            self._add(join.this, tables)
            if join.args.get("method"):  # NATURAL
                raise _Unclear
            alias = list(self.sources)[-1]
            for item in join.args.get("using") or []:
                name = item.name.lower()
                other = next((a for a in before if name in self.sources[a].columns), None)
                if other is None:
                    raise _Unclear
                self.ties += [((alias, name), frozenset({(other, name)})), ((other, name), frozenset({(alias, name)}))]
            self._conditions(join.args.get("on"))
        where = select.args.get("where")
        self._conditions(where.this if where is not None else None)

    def _add(self, node: exp.Expression, tables: Dict[str, Table]) -> None:
        alias = (node.alias_or_name or "").lower()
        if not alias or alias in self.sources:
            raise _Unclear
        if isinstance(node, exp.Table):
            name = node.name.lower()
            if name in self.ctes:
                source = _derived(self.ctes[name], name)
            elif name in tables:
                table = tables[name]
                source = Source(node, name, table.columns, [frozenset(table.key)] if table.key else [])
            else:
                raise _Unclear
        elif isinstance(node, exp.Subquery):
            source = _derived(node, alias)
        else:
            raise _Unclear
        self.sources[alias] = source

    def column(self, node: exp.Column) -> Optional[Column]:
        """Which source a column belongs to; None for one of an outer query."""
        name, alias = node.name.lower(), (node.table or "").lower()
        if alias:
            return (alias, name) if alias in self.sources else None
        owners = [a for a, s in self.sources.items() if name in s.columns]
        if len(owners) != 1:
            raise _Unclear
        return owners[0], name

    def columns(self, node: exp.Expression) -> FrozenSet[Column]:
        if node.find(exp.Select):
            raise _Unclear
        found = {self.column(c) for c in node.find_all(exp.Column)}
        return frozenset(c for c in found if c is not None)

    def _conditions(self, node: Optional[exp.Expression]) -> None:
        if node is None:
            return
        for part in node.flatten() if isinstance(node, exp.And) else [node]:
            part = part.unnest()
            if isinstance(part, exp.And):
                self._conditions(part)
            elif isinstance(part, exp.EQ):
                for one, other in ((part.left, part.right), (part.right, part.left)):
                    if isinstance(one, exp.Column) and not other.find(exp.Select):
                        target = self.column(one)
                        if target is not None:
                            self.ties.append((target, self.columns(other)))

    def _settles(self, alias: str, columns: FrozenSet[str], ask: bool) -> bool:
        source = self.sources[alias]
        if any(key <= columns for key in source.keys):
            return True
        if not ask or not columns or self.is_unique is None:
            return False
        if (alias, columns) not in self.asked:
            names = ", ".join(exp.to_identifier(c, quoted=True).sql(self.dialect) for c in sorted(columns))
            node = source.node.copy()
            node.set("alias", None)
            body = f"SELECT 1 AS x FROM {node.sql(self.dialect)} AS s WHERE " + " AND ".join(
                f"{exp.to_identifier(c, quoted=True).sql(self.dialect)} IS NOT NULL" for c in sorted(columns)
            ) + f" GROUP BY {names} HAVING COUNT(*) > 1 LIMIT 1"
            if self.ctes:
                body = "WITH " + ", ".join(f"{n} AS ({_select(q).sql(self.dialect)})" for n, q in self.ctes.items()) + " " + body
            answer = self.is_unique(body)
            if answer is None:
                raise _Unclear  # could not be checked: do not reject on a guess
            self.asked[(alias, columns)] = answer
        return self.asked[(alias, columns)]

    def unsettled(self, start: Set[str], may_ask: bool = True) -> Set[str]:
        """The sources that can hold several rows for one row of each source in ``start``."""
        settled: Set[str] = set(start)
        known: Set[Column] = set()
        for ask in (False, True) if may_ask else (False,):
            moved = True
            while moved:
                moved = False
                for target, needs in self.ties:
                    if target not in known and all(c in known or c[0] in settled for c in needs):
                        known.add(target)
                        moved = True
                for alias in self.sources:
                    if alias not in settled and self._settles(alias, frozenset(c for a, c in known if a == alias), ask):
                        settled.add(alias)
                        moved = True
        return set(self.sources) - settled


def _own_aggregates(select: exp.Select) -> List[exp.Expression]:
    return [a for a in select.find_all(exp.Sum, exp.Avg, exp.Count)
            if a.find_ancestor(exp.Select) is select and not (a.this is not None and a.this.find(exp.AggFunc))]


def _values(agg: exp.Expression) -> exp.Expression:
    """What is added up, without the conditions that only choose rows: CASE WHEN c.year = 2025 THEN x END -> x."""
    case = agg.this
    if isinstance(case, exp.Case) and case.this is None:
        parts = [b.args.get("true") for b in case.args.get("ifs") or []] + [case.args.get("default")]
        return exp.Tuple(expressions=[p.copy() for p in parts if p is not None])
    return case


def _group_columns(select: exp.Select, joins: _Joins) -> FrozenSet[Column]:
    group, out = select.args.get("group"), set()
    for item in group.expressions if group is not None else []:
        if isinstance(item, exp.Literal) and item.is_int and 0 < int(item.this) <= len(select.expressions):
            item = select.expressions[int(item.this) - 1].unalias()
        elif isinstance(item, exp.Column) and not item.table:
            item = next((e.this for e in select.expressions if isinstance(e, exp.Alias)
                         and e.alias.lower() == item.name.lower()), item)
        if isinstance(item, exp.Column):
            column = joins.column(item)
            if column is not None:
                out.add(column)
    return frozenset(out)


def _examine(select: exp.Select, joins: _Joins) -> Optional[Finding]:
    aggregates = _own_aggregates(select)
    if len(joins.sources) < 2 or not aggregates:
        return None
    # Declared keys settle nearly every query; only the rest cost a question to the database.
    driver = any(not joins.unsettled({alias}, may_ask=False) for alias in joins.sources) \
        or any(not joins.unsettled({alias}) for alias in joins.sources)
    shown = {a: s.name if not s.derived or s.name != a else f"subquery {a}" for a, s in joins.sources.items()}
    for agg in aggregates:
        distinct = isinstance(agg.this, exp.Distinct)
        if distinct and driver:
            continue
        used = {a for a, _ in joins.columns(agg.this if distinct else _values(agg))}
        if distinct:
            groups = _group_columns(select, joins)
            if used and groups and any(a not in used and a in joins.unsettled(used) for a, _ in groups):
                names = sorted({c for a, c in groups if a in joins.unsettled(used)})
                return Finding(f"one row of {', '.join(sorted(shown[a] for a in used))} can count for several values of "
                               f"{', '.join(names)}, so the groups add up to more than there are and their order can "
                               "mislead. Say so in the answer, or give each row one group.", False)
            continue
        if driver and (isinstance(agg, exp.Count) or not used
                       or not any(joins.sources[a].derived for a in used)):
            continue  # rows of the driver; declared parent/child links are checked by ``fanout``
        counted = used or {min(joins.sources, key=lambda a: len(joins.unsettled({a})))}
        repeats = joins.unsettled(counted)
        if not repeats:
            continue
        return Finding(
            f"{agg.sql(joins.dialect)} counts rows more than once: one row of {', '.join(sorted(shown[a] for a in counted))} "
            f"matches several rows of {', '.join(sorted(shown[a] for a in repeats))}. Join on something that has one match "
            "per row, or reduce the repeating side to one row per join value first (a subquery with GROUP BY on the join "
            "column, or ROW_NUMBER() ... = 1 to keep the main one), or aggregate each side in its own subquery and join "
            "the totals.", True)
    return None


def check_cardinality(parsed: Optional[exp.Expression], tables: Dict[str, Table], is_unique: Optional[Probe] = None,
                      dialect: str = "postgres") -> Optional[Finding]:
    """The first aggregate a join inflates, else a note about rows that count in several groups, else None."""
    if parsed is None:
        return None
    note = None
    ctes: Dict[str, exp.Expression] = {}
    for cte in parsed.find_all(exp.CTE):
        ctes[cte.alias.lower()] = cte.this
    for select in parsed.find_all(exp.Select):
        try:
            found = _examine(select, _Joins(select, tables, ctes, is_unique, dialect))
        except _Unclear:
            continue
        if found is not None and found.inflated:
            return found
        note = note or found
    return note

"""Governed semantic model: the planner chooses, code writes the SQL.

The semantic layer's ``semantic_model`` section declares facts (with explicit
join roles), dimensions and measures. The planner returns a ``ModelPlan`` that
names them by id; ``compile_plan`` turns it into SQL deterministically:

- each fact is aggregated on its own; an all-channel measure is a UNION ALL of
  per-channel aggregates, never a join of two fact tables (no fan traps);
- a dimension reaches its table through the fact's declared role (catalog
  sales -> sold date, not ship date) and optional hops (customer -> address);
- entities with a key (stores, customers, warehouses) are grouped by the key
  and displayed by name, since names repeat;
- rankings leave out NULL groups; weekly snapshots are summed within a week
  and averaged across weeks;
- filter values are typed and quoted here; the SQL still goes through the
  normal validator before it runs.

A plan the model cannot express raises ``NotCompilable`` and the workflow
falls back to generated SQL.
"""
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, Field, create_model


class ModelError(ValueError):
    """The semantic_model section is malformed."""


class NotCompilable(ValueError):
    """The plan asks for something the governed model cannot express."""


# ---- model -------------------------------------------------------------------------
@dataclass(frozen=True)
class Role:
    column: str  # foreign key on the fact table
    table: str   # logical table it reaches
    key: str     # that table's key


@dataclass(frozen=True)
class Hop:
    table: str
    from_column: str  # column on the previous table
    key: str


@dataclass(frozen=True)
class Fact:
    name: str
    table: str
    alias: str
    roles: Dict[str, Role]
    joins: Tuple[str, ...] = ()
    snapshot: str = ""  # column whose values are snapshot periods (inventory week)


@dataclass(frozen=True)
class Dimension:
    name: str
    role: str
    columns: Tuple[str, ...]
    key: str = ""
    hops: Tuple[Hop, ...] = ()
    type: str = "text"
    description: str = ""
    table: str = ""  # logical table holding the columns: the role's table, or the last hop's
    blank: Tuple[str, ...] = ()  # stored values that mean "not recorded" ("Does Not Apply"): never ranked


@dataclass(frozen=True)
class Measure:
    name: str
    fact: str = ""
    sql: str = ""
    sum_of: Tuple[str, ...] = ()
    additive: bool = True
    description: str = ""
    # Column values the measure already stands for: cyclists_injured needs no person_type or injury_status filter.
    implies: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class SemanticModel:
    facts: Dict[str, Fact]
    dimensions: Dict[str, Dimension]
    measures: Dict[str, Measure]
    _plan_type: Dict[str, type] = field(default_factory=dict, repr=False, compare=False)

    def fact_names(self, measure: str) -> List[str]:
        m = self.measures[measure]
        return [self.measures[c].fact for c in m.sum_of] if m.sum_of else [m.fact]

    def supports(self, measure: str, dimension: str) -> bool:
        role = self.dimensions[dimension].role
        return all(role in self.facts[f].roles for f in self.fact_names(measure))


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TYPES = {"text", "int", "date"}


def _keys(where: str, body: dict, allowed: set) -> None:
    extra = set(body) - allowed
    if extra:
        raise ModelError(f"{where}: unknown keys {sorted(extra)}")


def _ident(where: str, value) -> str:
    text = str(value or "")
    if not _IDENT.match(text):
        raise ModelError(f"{where}: {text!r} is not a plain identifier")
    return text


def parse_model(raw: Optional[dict], columns: Dict[str, Sequence[str]]) -> Optional[SemanticModel]:
    """Parse and check the semantic_model section against the layer's tables and columns."""
    if not raw:
        return None
    _keys("semantic_model", raw, {"facts", "dimensions", "measures"})

    def column(where: str, table: str, name: str) -> str:
        if table not in columns:
            raise ModelError(f"{where}: table {table!r} is not in the semantic layer")
        if name not in columns[table]:
            raise ModelError(f"{where}: {table}.{name} is not a listed column")
        return name

    facts: Dict[str, Fact] = {}
    pending = dict(raw.get("facts") or {})
    for name, body in pending.items():
        body = body or {}
        where = f"semantic_model.facts.{name}"
        _keys(where, body, {"table", "alias", "roles", "roles_from", "joins", "snapshot"})
        table = _ident(where, body.get("table"))
        if table not in columns:
            raise ModelError(f"{where}: table {table!r} is not in the semantic layer")
        roles: Dict[str, Role] = {}
        source = body.get("roles")
        if body.get("roles_from"):
            other = (pending.get(body["roles_from"]) or {}).get("roles")
            if other is None:
                raise ModelError(f"{where}: roles_from {body['roles_from']!r} is not a fact with roles")
            source = other
        for role, spec in (source or {}).items():
            spec = spec or {}
            _keys(f"{where}.roles.{role}", spec, {"column", "table", "key"})
            target = _ident(f"{where}.roles.{role}", spec.get("table"))
            roles[_ident(where, role)] = Role(column(f"{where}.roles.{role}", table, spec.get("column")), target,
                                              column(f"{where}.roles.{role}", target, spec.get("key")))
        snapshot = str(body.get("snapshot") or "")
        if snapshot:
            column(where, table, snapshot)
        facts[str(name)] = Fact(str(name), table, _ident(where, body.get("alias")), roles,
                                tuple(str(j) for j in body.get("joins") or ()), snapshot)

    role_targets = {role: r.table for f in facts.values() for role, r in f.roles.items()}
    dimensions: Dict[str, Dimension] = {}
    for name, body in (raw.get("dimensions") or {}).items():
        body = body or {}
        where = f"semantic_model.dimensions.{name}"
        _keys(where, body, {"role", "column", "columns", "key", "hops", "type", "description", "blank"})
        role = str(body.get("role") or "")
        if role not in role_targets:
            raise ModelError(f"{where}: no fact has the role {role!r}")
        table = role_targets[role]
        hops = []
        for i, hop in enumerate(body.get("hops") or []):
            _keys(f"{where}.hops[{i}]", hop, {"table", "from", "key"})
            nxt = _ident(where, hop.get("table"))
            hops.append(Hop(nxt, column(f"{where}.hops[{i}]", table, hop.get("from")),
                            column(f"{where}.hops[{i}]", nxt, hop.get("key"))))
            table = nxt
        cols = body.get("columns") or ([body["column"]] if body.get("column") else [])
        if not cols:
            raise ModelError(f"{where}: needs column or columns")
        cols = tuple(column(where, table, c) for c in cols)
        key = column(where, table, body["key"]) if body.get("key") else ""
        kind = str(body.get("type") or "text")
        if kind not in _TYPES:
            raise ModelError(f"{where}: type must be one of {sorted(_TYPES)}")
        dimensions[str(name)] = Dimension(str(name), role, cols, key, tuple(hops), kind,
                                          str(body.get("description") or ""), table,
                                          tuple(str(b) for b in body.get("blank") or ()))

    measures: Dict[str, Measure] = {}
    for name, body in (raw.get("measures") or {}).items():
        body = body or {}
        where = f"semantic_model.measures.{name}"
        _keys(where, body, {"fact", "sql", "sum_of", "additive", "description", "implies"})
        if body.get("sum_of"):
            measures[str(name)] = Measure(str(name), sum_of=tuple(str(x) for x in body["sum_of"]),
                                          description=str(body.get("description") or ""))
            continue
        fact = str(body.get("fact") or "")
        if fact not in facts:
            raise ModelError(f"{where}: fact {fact!r} is not declared")
        if not body.get("sql"):
            raise ModelError(f"{where}: needs sql")
        measures[str(name)] = Measure(str(name), fact, str(body["sql"]), (), bool(body.get("additive", True)),
                                      str(body.get("description") or ""),
                                      tuple((str(k).lower(), str(v).lower()) for k, v in (body.get("implies") or {}).items()))
    for m in measures.values():
        for part in m.sum_of:
            p = measures.get(part)
            if p is None or p.sum_of:
                raise ModelError(f"semantic_model.measures.{m.name}: {part!r} must be a single-fact measure")
            if not p.additive:
                raise ModelError(f"semantic_model.measures.{m.name}: {part!r} is not additive")
            if facts[p.fact].snapshot:
                raise ModelError(f"semantic_model.measures.{m.name}: snapshot measure {part!r} cannot be summed")
    return SemanticModel(facts, dimensions, measures)


# ---- plan ----------------------------------------------------------------------------
OPERATORS = ("equals", "in", "not_equals", "between", "at_least", "at_most")


class ModelFilter(BaseModel):
    dimension: str
    operator: Literal[OPERATORS] = "equals"  # type: ignore[valid-type]
    values: List[str] = Field(default_factory=list)


class ModelPlan(BaseModel):
    compilable: bool = Field(default=False, description="false when the question needs anything the listed "
                                                         "measures and dimensions cannot express")
    measures: List[str] = Field(default_factory=list)
    group_by: List[str] = Field(default_factory=list)
    filters: List[ModelFilter] = Field(default_factory=list)
    top_n: Optional[int] = Field(default=None, ge=1, le=500)
    order: Optional[Literal["asc", "desc"]] = None


def plan_type(model: SemanticModel) -> type:
    """ModelPlan whose measure and dimension fields only accept this model's ids (JSON-schema enums)."""
    cached = model._plan_type.get("plan")
    if cached is not None:
        return cached
    measure_id = Literal[tuple(model.measures)]  # type: ignore[misc]
    dimension_id = Literal[tuple(model.dimensions)]  # type: ignore[misc]
    filt = create_model("GovernedFilter", __base__=ModelFilter, dimension=(dimension_id, ...))
    plan = create_model("GovernedPlan", __base__=ModelPlan,
                        measures=(List[measure_id], Field(default_factory=list)),
                        group_by=(List[dimension_id], Field(default_factory=list)),
                        filters=(List[filt], Field(default_factory=list)))
    model._plan_type["plan"] = plan
    return plan


def describe(model: SemanticModel, enum_values: Callable[[str, str], Sequence[str]] = lambda t, c: ()) -> str:
    """The measures and dimensions, as the planner sees them."""
    lines = ["MEASURES (pick by id):"]
    for m in model.measures.values():
        lines.append(f"- {m.name}: {m.description}")
    lines.append("DIMENSIONS (group or filter by id):")
    for d in model.dimensions.values():
        values = list(enum_values(d.table, d.columns[0]))
        shown = f" Values: {', '.join(values[:12])}." if values and len(d.columns) == 1 else ""
        lines.append(f"- {d.name}: {d.description}.{shown}")
    return "\n".join(lines)


# ---- compiler ------------------------------------------------------------------------
@dataclass
class Compiled:
    sql: str
    bound: List[Tuple[str, str, Tuple[str, ...]]]  # (logical table, column, values) of every filter


def _literal(dim: Dimension, value: str) -> str:
    text = str(value).strip()
    if dim.type == "int":
        if not re.fullmatch(r"-?\d+", text):
            raise NotCompilable(f"{dim.name} needs a whole number, got {value!r}")
        return str(int(text))
    if dim.type == "date":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            raise NotCompilable(f"{dim.name} needs a YYYY-MM-DD date, got {value!r}")
        return f"DATE '{text}'"
    return "'" + text.replace("'", "''") + "'"


class _Joins:
    """Joins one fact needs, one alias per (role, hops) path."""

    def __init__(self, fact: Fact, physical: Callable[[str], str]):
        self.fact, self.physical = fact, physical
        self.lines: List[str] = []
        self.aliases: Dict[Tuple[str, ...], str] = {}

    def alias_for(self, dim: Dimension) -> str:
        role = self.fact.roles.get(dim.role)
        if role is None:
            raise NotCompilable(f"{dim.name} is not available for {self.fact.name}")
        path: Tuple[str, ...] = (dim.role,)
        if role.table == self.fact.table and role.column == role.key:
            self.aliases.setdefault(path, self.fact.alias)  # the fact's own table: no self-join
        if path not in self.aliases:
            alias = f"{dim.role}_t"
            self.lines.append(f"JOIN {self.physical(role.table)} {alias} ON {alias}.{role.key} = "
                              f"{self.fact.alias}.{role.column}")
            self.aliases[path] = alias
        alias = self.aliases[path]
        for i, hop in enumerate(dim.hops):
            path = path + (hop.table, hop.from_column)
            if path not in self.aliases:
                nxt = f"{dim.role}_t{i + 1}"
                self.lines.append(f"JOIN {self.physical(hop.table)} {nxt} ON {nxt}.{hop.key} = "
                                  f"{alias}.{hop.from_column}")
                self.aliases[path] = nxt
            alias = self.aliases[path]
        return alias


def _out_names(dim: Dimension) -> List[str]:
    return [dim.name] if len(dim.columns) == 1 else list(dim.columns)


def _block(fact: Fact, physical, measures: List[Tuple[str, str]], dims: List[Dimension],
           filters: List[Tuple[Dimension, str, List[str]]], ranking: bool, keys: bool,
           extra_group: Sequence[str] = ()) -> str:
    """SELECT dims (+ keys), measures FROM fact JOIN ... WHERE ... GROUP BY ..."""
    joins = _Joins(fact, physical)
    select: List[str] = []
    group: List[str] = []
    where: List[str] = []
    for dim in dims:
        alias = joins.alias_for(dim)
        if dim.key and keys:
            select.append(f"{alias}.{dim.key} AS {dim.key}")
        if dim.key:
            group.append(f"{alias}.{dim.key}")
        for col, out in zip(dim.columns, _out_names(dim)):
            select.append(f"{alias}.{col} AS {out}")
            group.append(f"{alias}.{col}")
        if ranking:
            where.extend([f"{alias}.{dim.key} IS NOT NULL"] if dim.key else
                         [f"{alias}.{col} IS NOT NULL" for col in dim.columns])
            if dim.blank and len(dim.columns) == 1:
                where.append(f"{alias}.{dim.columns[0]} NOT IN ({', '.join(_literal(dim, b) for b in dim.blank)})")
    for dim, op, values in filters:
        if len(dim.columns) != 1:
            raise NotCompilable(f"{dim.name} cannot be filtered on")
        target = f"{joins.alias_for(dim)}.{dim.columns[0]}"
        lits = [_literal(dim, v) for v in values]
        if not lits:
            raise NotCompilable(f"the {dim.name} filter has no value")
        if op == "equals" and len(lits) == 1:
            where.append(f"{target} = {lits[0]}")
        elif op in ("equals", "in"):
            where.append(f"{target} IN ({', '.join(lits)})")
        elif op == "not_equals":
            where.append(f"{target} NOT IN ({', '.join(lits)})")
        elif op == "between" and len(lits) == 2:
            where.append(f"{target} BETWEEN {lits[0]} AND {lits[1]}")
        elif op == "at_least" and len(lits) == 1:
            where.append(f"{target} >= {lits[0]}")
        elif op == "at_most" and len(lits) == 1:
            where.append(f"{target} <= {lits[0]}")
        else:
            raise NotCompilable(f"operator {op} with {len(lits)} values on {dim.name}")
    for name in extra_group:
        select.append(f"{fact.alias}.{name} AS {name}")
        group.append(f"{fact.alias}.{name}")
    select.extend(f"{sql} AS {alias}" for sql, alias in measures)
    parts = [f"SELECT {', '.join(select)}", f"FROM {physical(fact.table)} {fact.alias}", *fact.joins, *joins.lines]
    if where:
        parts.append("WHERE " + " AND ".join(where))
    if group:
        parts.append("GROUP BY " + ", ".join(group))
    return " ".join(parts)


def _order(dims: List[Dimension], measure_alias: str, plan: ModelPlan) -> str:
    if plan.top_n:
        return f" ORDER BY {measure_alias} {(plan.order or 'desc').upper()} LIMIT {plan.top_n}"
    time = [n for d in dims if d.role == "date" for n in _out_names(d)]
    return (" ORDER BY " + ", ".join(time) if time else "") + " LIMIT 500"


def _pinned_snapshot(dims: List[Dimension], filters) -> bool:
    """One snapshot period per group: grouped by day, or a single day filtered."""
    if any(d.role == "date" and d.type == "date" for d in dims):
        return True
    return any(d.role == "date" and d.type == "date" and op == "equals" and len(v) == 1 for d, op, v in filters)


def _merge_value_filters(filters):
    """Several equals/in filters on one dimension become one IN list.

    "x = a AND x = b" can never match, so a plan listing the values a question
    names ("each type of location (condo, apartment, single family)") as
    separate filters means any of them.
    """
    merged: list = []
    lists: Dict[str, list] = {}
    for d, op, vals in filters:
        if op in ("equals", "in"):
            if d.name in lists:
                lists[d.name].extend(v for v in vals if v not in lists[d.name])
                continue
            vals = list(vals)
            lists[d.name] = vals
            merged.append([d, op, vals])
        else:
            merged.append([d, op, vals])
    return [(d, "in" if op in ("equals", "in") and len(v) > 1 else op, v) for d, op, v in merged]


def compile_plan(model: SemanticModel, plan: ModelPlan, physical: Callable[[str], str] = lambda t: t,
                 required: Sequence[Tuple[str, str, str]] = ()) -> Compiled:
    """SQL for a governed plan, or NotCompilable.

    ``required`` are (logical table, column, value) filters found by value
    linking; each must be in the plan, and a missing one is added on the first
    dimension that holds that column and that the measure can reach.
    """
    if not plan.compilable:
        raise NotCompilable("the planner marked the question as not expressible")
    if not plan.measures:
        raise NotCompilable("no measure")
    unknown = [m for m in plan.measures if m not in model.measures]
    unknown += [d for d in plan.group_by if d not in model.dimensions]
    unknown += [f.dimension for f in plan.filters if f.dimension not in model.dimensions]
    if unknown:
        raise NotCompilable(f"unknown ids: {unknown}")
    measures = list(dict.fromkeys(plan.measures))
    composite = [m for m in measures if model.measures[m].sum_of]
    if composite and len(measures) > 1:
        raise NotCompilable("an all-channel measure must be asked for on its own")
    facts = {f for m in measures for f in model.fact_names(m)}
    if not composite and len(facts) > 1:
        raise NotCompilable("measures from different facts")
    dims = [model.dimensions[d] for d in dict.fromkeys(plan.group_by)]
    filters = [(model.dimensions[f.dimension], f.operator, [str(v) for v in f.values]) for f in plan.filters]

    for table, col, value in required:
        if any(d.table == table and col in d.columns and any(str(v).lower() == str(value).lower() for v in vals)
               for d, _, vals in filters):
            continue
        if all((col.lower(), str(value).lower()) in model.measures[m].implies for m in measures):
            continue
        usable = [d for d in model.dimensions.values() if d.table == table and d.columns == (col,)
                  and all(model.supports(m, d.name) for m in measures)]
        if not usable:
            raise NotCompilable(f"{table}.{col} = {value!r} cannot be applied to {', '.join(measures)}")
        filters.append((usable[0], "equals", [str(value)]))
    filters = _merge_value_filters(filters)

    for m in measures:
        for d in dims + [d for d, _, _ in filters]:
            if not model.supports(m, d.name):
                raise NotCompilable(f"{d.name} is not available for {m}")
    ranking = bool(plan.top_n)
    bound = [(d.table, d.columns[0], tuple(v)) for d, _, v in filters if len(d.columns) == 1]

    if composite:
        parts = [model.measures[p] for p in model.measures[composite[0]].sum_of]
        blocks = [_block(model.facts[p.fact], physical, [(p.sql, "m")], dims, filters, ranking, keys=True)
                  for p in parts]
        labels = [n for d in dims for n in _out_names(d)]
        group = [d.key for d in dims if d.key] + labels
        sql = (f"SELECT {', '.join(labels + [f'SUM(m) AS {composite[0]}'])} FROM ("
               + " UNION ALL ".join(blocks) + ") u"
               + (f" GROUP BY {', '.join(group)}" if group else "")
               + _order(dims, composite[0], plan))
        return Compiled(sql, bound)

    fact = model.facts[model.measures[measures[0]].fact]
    if fact.snapshot and not _pinned_snapshot(dims, filters):
        # Sum within each snapshot period, then average across periods.
        inner = _block(fact, physical, [(model.measures[m].sql, m) for m in measures], dims, filters, ranking,
                       keys=True, extra_group=[fact.snapshot])
        labels = [n for d in dims for n in _out_names(d)]
        group = [d.key for d in dims if d.key] + labels
        sql = (f"SELECT {', '.join(labels + [f'AVG({m}) AS {m}' for m in measures])} FROM ({inner}) w"
               + (f" GROUP BY {', '.join(group)}" if group else "") + _order(dims, measures[0], plan))
        return Compiled(sql, bound)

    sql = _block(fact, physical, [(model.measures[m].sql, m) for m in measures], dims, filters, ranking,
                 keys=False) + _order(dims, measures[0], plan)
    return Compiled(sql, bound)


# ---- grounding -------------------------------------------------------------------------
_RELATIVE = re.compile(r"\b(last|this|previous|prior|current|next|latest|recent|ago|now|today|yesterday)\b")
_PERIOD_WORDS = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|"
                           r"december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|quarter|q[1-4]|first|"
                           r"second|third|fourth|month)\b")


def _words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


_N_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_ASKED_N = re.compile(r" (?:top|bottom|which|what|the) (\d{1,3}|" + "|".join(_N_WORDS) + r") ")
_HIGH = re.compile(r" (?:top|most|highest|largest|biggest|greatest|longest|slowest) ")
_LOW = re.compile(r" (?:bottom|least|fewest|lowest|smallest|shortest|fastest|quickest) ")


def complete_ranking(plan: ModelPlan, question: str) -> Optional[str]:
    """Fill in a ranking the question states but the planner left out ("which 5 agencies take the longest").

    Returns why the plan cannot be used when the direction is unclear ("best 5" depends on the measure).
    """
    q = " " + " ".join(_words(question)) + " "
    asked = _ASKED_N.search(q)
    high, low = bool(_HIGH.search(q)), bool(_LOW.search(q))
    if plan.top_n or not plan.group_by or not asked or not (high or low or re.search(r" (?:best|worst) ", q)):
        return None
    if high == low:
        return "the ranking direction is unclear"
    if len(plan.measures) != 1:
        return "a ranking needs one measure"
    plan.top_n = _N_WORDS.get(asked.group(1)) or int(asked.group(1)) or None
    plan.order = "desc" if high else "asc"
    return None


def ungrounded(model: SemanticModel, plan: ModelPlan, question: str, resolved: Sequence[str] = (),
               previous: Optional[dict] = None) -> Optional[str]:
    """Why a filter value is not backed by the conversation, or None when every value is.

    A text value must appear in the question, have been found by value linking
    (``resolved``: "widowed" -> W) or come from the previous plan of a
    follow-up. A year must be typed or implied by a relative phrase ("last
    year"); a date needs digits or "latest"; a month or quarter number needs a
    period word or the number itself. The planner never adds a filter on its own.
    """
    q = " " + " ".join(_words(question)) + " "
    linked = {str(v).lower() for v in resolved}
    carried = {str(v).lower() for f in ((previous or {}).get("filters") or []) for v in f.get("values") or []}
    for f in plan.filters:
        dim = model.dimensions.get(f.dimension)
        if dim is None:
            return f"unknown dimension {f.dimension}"
        for value in f.values:
            text = str(value).strip()
            low = text.lower()
            if low in carried or low in linked:
                continue
            if dim.type == "text":
                words = _words(text)
                if not words or not re.search(r" " + re.escape(" ".join(words)) + r"(s|es)? ", q):
                    return f"{dim.name} = {text!r} is not in the question"
            elif dim.name == "year" or dim.columns[0].endswith("year"):
                if f" {low} " not in q and not _RELATIVE.search(q):
                    return f"year {text} is not in the question"
            elif dim.type == "date":
                if not (set(re.findall(r"\d+", text)) & set(_words(question))) and not _RELATIVE.search(q):
                    return f"date {text} is not in the question"
            elif f" {low} " not in q and not _PERIOD_WORDS.search(q):
                return f"{dim.name} = {text} is not in the question"
    return None

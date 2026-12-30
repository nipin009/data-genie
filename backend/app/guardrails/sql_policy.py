"""AST-based policy for generated SQL.

Every rule works on the SQLGlot syntax tree, never on raw text, and the SQL
that is executed is regenerated from the checked tree. This closes the gap
between "what was validated" and "what runs": a trailing comment cannot hide
the row bound, and bounding the outer query never rewrites inner LIMITs.

Rules fall into two groups:
- security rules (always enforced): statement type, writes, schemas, tables,
  columns, sensitive data, functions, casts, LIMIT/OFFSET form;
- complexity rules (cartesian products, join count, nesting depth, person-level
  row caps), which can run in ``report`` mode while a rollout is evaluated.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

import sqlglot
import sqlglot.expressions as exp

from .policy import get_policy

_SET_OPS = (exp.Union, exp.Intersect, exp.Except)
_WRITE_NODE_NAMES = (
    "Insert", "Update", "Delete", "Drop", "Create", "Command", "Merge", "TruncateTable",
    "Copy", "Alter", "AlterTable", "Grant", "Set", "Transaction", "Commit", "Rollback",
    "Pragma", "Use", "LoadData",
)
_WRITE_NODES = tuple(getattr(exp, name) for name in _WRITE_NODE_NAMES if hasattr(exp, name))
_SHAPE_NODES = tuple(getattr(exp, name) for name in ("Lateral", "Unnest", "TableSample") if hasattr(exp, name))
COMPLEXITY_CODES = {"cartesian_product", "too_many_joins", "too_complex", "row_detail"}


@dataclass
class ValidationResult:
    ok: bool
    error: Optional[str] = None
    tables: List[str] = field(default_factory=list)
    columns: List[str] = field(default_factory=list)
    has_limit: bool = False
    fixed_sql: Optional[str] = None  # normalized, bounded SQL regenerated from the AST
    code: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    ast: Optional[exp.Expression] = field(default=None, repr=False)
    row_detail_capped: bool = False
    effective_limit: Optional[int] = None


def _fail(code: str, message: str) -> ValidationResult:
    return ValidationResult(False, message, code=code)


def _nodes(tree: exp.Expression):
    for node in tree.walk():
        yield node[0] if isinstance(node, tuple) else node


def _is_int_literal(node: Optional[exp.Expression]) -> bool:
    return isinstance(node, exp.Literal) and node.is_int


def _is_scalar_select(node: Optional[exp.Expression]) -> bool:
    """True for a SELECT that yields exactly one row: aggregates, no GROUP BY."""
    if not isinstance(node, exp.Select) or node.args.get("group"):
        return False
    projections = node.expressions or []
    return bool(projections) and all(
        any(not isinstance(agg.parent, exp.Window) for agg in p.find_all(exp.AggFunc)) for p in projections
    )


def _single_row_source(source: Optional[exp.Expression], ctes: Dict[str, exp.Expression]) -> bool:
    if isinstance(source, exp.Subquery):
        return _is_scalar_select(source.this)
    if isinstance(source, exp.Table) and not source.db:
        cte = ctes.get((source.name or "").lower())
        return cte is not None and _is_scalar_select(cte.this)
    return False


def _select_depth(node: exp.Expression) -> int:
    depth, parent = 0, node.parent
    while parent is not None:
        if isinstance(parent, exp.Select):
            depth += 1
        parent = parent.parent
    return depth


def _function_name(fn: exp.Func) -> str:
    if isinstance(fn, exp.Anonymous):
        return (fn.name or "").upper()
    try:
        return (fn.sql_name() or "").upper()
    except Exception:
        return ""


def _is_person_level_listing(root: exp.Expression, person_columns: Set[str]) -> bool:
    if not isinstance(root, exp.Select) or root.args.get("group"):
        return False
    projected: Set[str] = set()
    for projection in root.expressions or []:
        if any(not isinstance(agg.parent, exp.Window) for agg in projection.find_all(exp.AggFunc)):
            return False
        projected.update((c.name or "").lower() for c in projection.find_all(exp.Column))
    return bool(projected & person_columns)


def validate_sql(
    sql: str,
    known_tables: Optional[Dict[str, Set[str]]] = None,
    max_rows: int = 500,
    join_edges: Optional[List[Tuple[str, str, str, str]]] = None,
    dialect: str = "postgres",
    analytics_schema: str = "public",
    exempt_row_detail: bool = False,
    mode: str = "enforce",
) -> ValidationResult:
    policy = get_policy()
    if not sql or not sql.strip():
        return _fail("empty_sql", "Empty SQL.")
    try:
        statements = [s for s in sqlglot.parse(sql.strip(), read=dialect) if s is not None]
    except Exception as e:
        return _fail("parse_error", f"SQL parse error: {e}")
    if not statements:
        return _fail("empty_sql", "Empty SQL.")
    if len(statements) > 1:
        return _fail("multiple_statements", "Multiple statements are not allowed; provide a single SELECT.")
    parsed = statements[0]

    if not isinstance(parsed, (exp.Select,) + _SET_OPS):
        if isinstance(parsed, _WRITE_NODES):
            return _fail("write_not_allowed", f"Only SELECT queries allowed, got {type(parsed).__name__}.")
        return _fail("not_select", f"Only SELECT queries allowed, got {type(parsed).__name__}.")

    # ---- statement shape ----
    for node in _nodes(parsed):
        if isinstance(node, _WRITE_NODES):
            return _fail("write_not_allowed", f"Non-SELECT node not allowed: {type(node).__name__}.")
        if isinstance(node, exp.Select):
            if node.args.get("into") is not None:
                return _fail("select_into", "SELECT INTO is not allowed.")
            if node.args.get("locks"):
                return _fail("locking_clause", "Row-locking clauses (FOR UPDATE/SHARE) are not allowed.")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            return _fail("recursive_cte", "Recursive CTEs are not allowed.")
        if _SHAPE_NODES and isinstance(node, _SHAPE_NODES):
            return _fail("lateral_not_allowed", f"{type(node).__name__} is not allowed.")
        if isinstance(node, exp.Cast):
            target = (node.to.sql() if node.to is not None else "").lower().split("(")[0].strip()
            if target in policy.forbidden_cast_types:
                return _fail("cast_not_allowed", f"Cast to '{target}' is not allowed.")
        if hasattr(exp, "Fetch") and isinstance(node, exp.Fetch):
            return _fail("limit_invalid", "FETCH is not allowed; use LIMIT.")

    # ---- functions: an intentionally small analytics allowlist ----
    for fn in parsed.find_all(exp.Func):
        # SQLGlot models boolean operators as Func subclasses in some versions.
        if isinstance(fn, (exp.And, exp.Or, exp.Not)):
            continue
        name = _function_name(fn)
        if name and name not in policy.allowed_functions:
            return _fail("function_not_allowed", f"Function '{name}' is not allowed.")

    # ---- LIMIT / OFFSET must be integer literals ----
    for limit in parsed.find_all(exp.Limit):
        if not _is_int_literal(limit.expression):
            return _fail("limit_invalid", "LIMIT must be an integer literal.")
    max_offset = policy.limit("max_offset", 10000)
    for offset in parsed.find_all(exp.Offset):
        if not _is_int_literal(offset.expression) or int(offset.expression.this) > max_offset:
            return _fail("offset_invalid", f"OFFSET must be an integer literal no greater than {max_offset}.")

    # ---- tables and schemas ----
    ctes: Dict[str, exp.Expression] = {
        (cte.alias_or_name or "").lower(): cte for cte in parsed.find_all(exp.CTE) if cte.alias_or_name
    }
    known_lower = ({k.lower(): {c.lower() for c in v} for k, v in known_tables.items()}
                   if known_tables is not None else None)
    alias_map: Dict[str, str] = {}
    table_names: List[str] = []
    for table in parsed.find_all(exp.Table):
        name = (table.name or "").lower()
        if table.args.get("catalog") is not None or (table.db and table.db.lower() != analytics_schema.lower()):
            return _fail("schema_not_allowed",
                         f"Table '{table.sql()}' is outside the approved '{analytics_schema}' schema.")
        is_cte = name in ctes and not table.db
        if not name or (known_lower is not None and not is_cte and name not in known_lower):
            return _fail("unknown_table", f"Unknown table '{table.name}'. Use only schema tables.")
        if not is_cte:
            table_names.append(name)
        alias_map[(table.alias_or_name or "").lower()] = name
        alias_map[name] = name

    # ---- projections and columns ----
    # A wildcard projection can include restricted PII columns without naming
    # them. COUNT(*) is fine: its star is nested in an aggregate.
    for select in parsed.find_all(exp.Select):
        for projection in select.expressions:
            target = projection.this if isinstance(projection, exp.Alias) else projection
            if isinstance(target, exp.Star) or (isinstance(target, exp.Column) and target.name == "*"):
                return _fail("wildcard_projection",
                             "Wildcard projections are not allowed; select approved columns explicitly.")

    aliases = {(a.alias_or_name or "").lower() for a in parsed.find_all(exp.Alias)}
    sources = set(alias_map) | set(ctes) | {(s.alias or "").lower() for s in parsed.find_all(exp.Subquery, exp.Lateral,
                                                                                             exp.Values, exp.Unnest)}
    physical_refs = [t for t in table_names if known_lower is not None and t in known_lower]
    for col in parsed.find_all(exp.Column):
        cname = (col.name or "").lower()
        if cname in ("", "*"):
            continue
        if cname in policy.sensitive_columns:
            return _fail("sensitive_column",
                         f"Column '{col.name}' is restricted to protect personal or payment data.")
        qualifier = (col.table or "").lower()
        if qualifier and qualifier not in sources:
            return _fail("unknown_column", f"'{col.table}' in '{col.sql()}' is not a table or alias of this query. "
                                           f"Its FROM and JOIN clauses define: {', '.join(sorted(sources - {''}))}.")
        if known_lower is None or cname in aliases:
            continue
        if qualifier:
            real = alias_map.get(qualifier, qualifier)
            if real in known_lower and cname not in known_lower[real]:
                return _fail("unknown_column", f"Unknown column '{col.sql()}'.")
        elif physical_refs and all(cname not in known_lower[t] for t in physical_refs):
            # A bare name that matches no referenced table is a typo, a
            # hallucination, or a whole-row reference such as SELECT c FROM t c.
            return _fail("unknown_column", f"Unknown column '{col.sql()}'.")

    # ---- joins ----
    # Reject fabricated joins: the ON predicate must name a column pair from the
    # reflected FK graph. A side that comes from a CTE or derived table is traced
    # back to its physical column ("WITH t AS (SELECT o.customer_id ...)" joined on
    # t.customer_id is dg_orders.customer_id); a side that is computed (an
    # aggregate or expression) cannot be checked and is not judged here.
    joins = list(parsed.find_all(exp.Join))
    if join_edges:
        allowed_pairs = {frozenset(((a.lower(), b.lower()), (c.lower(), d.lower()))) for a, b, c, d in join_edges}
        derived = dict(ctes)
        for sub in parsed.find_all(exp.Subquery):
            if sub.alias_or_name:
                derived[sub.alias_or_name.lower()] = sub
                alias_map.setdefault(sub.alias_or_name.lower(), sub.alias_or_name.lower())

        def lineage(source: str, column: str, depth: int = 0) -> Optional[Tuple[str, str]]:
            if known_lower is not None and source in known_lower and source not in derived:
                return source, column
            node = derived.get(source)
            select = node.this if node is not None else None
            if depth > 4 or not isinstance(select, exp.Select):
                return None
            local: Dict[str, str] = {}
            sources: List[str] = []
            for from_part in [select.args.get("from")] + list(select.args.get("joins") or []):
                inner = getattr(from_part, "this", None)
                if isinstance(inner, exp.Table):
                    name = (inner.name or "").lower()
                    local[(inner.alias_or_name or name).lower()] = name
                    local[name] = name
                    sources.append(name)
                elif isinstance(inner, exp.Subquery) and inner.alias_or_name:
                    local[inner.alias_or_name.lower()] = inner.alias_or_name.lower()
                    sources.append(inner.alias_or_name.lower())
            for projection in select.expressions:
                if (projection.alias_or_name or "").lower() != column:
                    continue
                target = projection.this if isinstance(projection, exp.Alias) else projection
                if not isinstance(target, exp.Column):
                    return None
                qualifier = (target.table or "").lower()
                inner_source = local.get(qualifier, qualifier) if qualifier else (sources[0] if len(sources) == 1 else "")
                return lineage(inner_source, (target.name or "").lower(), depth + 1) if inner_source else None
            return None

        parent = {(a.lower(), b.lower()): (c.lower(), d.lower()) for a, b, c, d in join_edges}

        def same_key(left: Tuple[str, str], right: Tuple[str, str]) -> bool:
            """Both hold the same key: complaints per zip code and crashes per zip code."""
            for _ in range(4):
                left, right = parent.get(left, left), parent.get(right, right)
            return left == right

        for join in joins:
            on = join.args.get("on")
            if on is None:
                continue
            pairs, shared = [], False
            for eq in on.find_all(exp.EQ):
                left, right = eq.left, eq.right
                if isinstance(left, exp.Column) and isinstance(right, exp.Column) and left.table and right.table:
                    lsrc = lineage(alias_map.get(left.table.lower(), left.table.lower()), left.name.lower())
                    rsrc = lineage(alias_map.get(right.table.lower(), right.table.lower()), right.name.lower())
                    if lsrc and rsrc:
                        pairs.append((lsrc, rsrc))
                        # Totals made in subqueries may meet on a key they share. Two raw event tables may not:
                        # their rows multiply (guardrails/cardinality.py checks what the subqueries hold).
                        prepared = any(alias_map.get(c.table.lower(), c.table.lower()) in derived for c in (left, right))
                        shared = shared or (prepared and same_key(lsrc, rsrc))
            if pairs and not shared and not any(frozenset(pair) in allowed_pairs for pair in pairs):
                return _fail("join_not_fk", "JOIN condition does not match an allowed foreign-key relationship.")

    complexity: List[Tuple[str, str]] = []
    max_joins = policy.limit("max_joins", 6)
    max_total = policy.limit("max_joins_total", max_joins)
    per_select: Dict[int, int] = {}
    for join in joins:
        owner = id(join.find_ancestor(exp.Select))
        per_select[owner] = per_select.get(owner, 0) + 1
    if max(per_select.values(), default=0) > max_joins:
        complexity.append(("too_many_joins", f"One SELECT uses {max(per_select.values())} joins; the limit is {max_joins}."))
    elif len(joins) > max_total:
        complexity.append(("too_many_joins", f"Query uses {len(joins)} joins in all; the limit is {max_total}."))
    for join in joins:
        if join.args.get("on") is None and not join.args.get("using") and not _single_row_source(join.this, ctes):
            complexity.append(("cartesian_product",
                               "Comma joins, CROSS JOIN and JOIN without ON produce a cartesian product."))
            break
    max_depth = policy.limit("max_subquery_depth", 3)
    depth = max((_select_depth(s) for s in parsed.find_all(exp.Select)), default=0)
    if depth > max_depth:
        complexity.append(("too_complex", f"Subqueries are nested {depth} levels deep; the limit is {max_depth}."))

    warnings: List[str] = []
    for code, message in complexity:
        if mode == "report":
            warnings.append(code)
        else:
            return _fail(code, message)

    # ---- bound the outermost query only ----
    effective = max_rows
    row_detail_capped = False
    if not exempt_row_detail and _is_person_level_listing(parsed, set(policy.person_level_columns)):
        cap = policy.limit("row_detail_limit", 100)
        if 0 < cap < effective:
            if mode == "report":
                warnings.append("row_detail")
            else:
                effective, row_detail_capped = cap, True
    outer_limit = parsed.args.get("limit")
    if outer_limit is None:
        parsed.set("limit", exp.Limit(expression=exp.Literal.number(effective)))
    elif int(outer_limit.expression.this) > effective:
        outer_limit.set("expression", exp.Literal.number(effective))

    try:
        fixed = parsed.sql(dialect=dialect, comments=False)
        sqlglot.parse_one(fixed, read=dialect)
    except Exception as e:
        return _fail("regenerate_failed", f"Normalized SQL could not be regenerated: {e}")

    columns = [c.sql() for c in parsed.find_all(exp.Column)][:50]
    return ValidationResult(True, None, sorted(set(table_names)), columns, True, fixed,
                            warnings=warnings, ast=parsed, row_detail_capped=row_detail_capped,
                            effective_limit=effective)

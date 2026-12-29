"""Safe live-value linking for natural-language filters.

Values are read only from reflected, non-sensitive text columns.  Matching a
user phrase such as "Books" to ``dg_categories.category_name`` turns an
otherwise implicit request into an explicit, verifiable SQL requirement.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from sqlalchemy import text

from .config import get_settings
from .db import readonly_session
from .schema_catalog import metadata_for
from .schema_introspection import SchemaSnapshot
from .guardrails.policy import get_policy
from .query_spec import FilterSpec

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SENSITIVE_COLUMNS = get_policy().sensitive_columns
_DIRECT_IDENTIFIER_COLUMNS = get_policy().direct_identifier_columns
# Above this estimated size, read PostgreSQL's planner statistics instead of
# scanning the table with SELECT DISTINCT.
_LARGE_TABLE_ROWS = 50_000
_METRIC_WORDS = {"sales", "sale", "revenue", "orders", "order", "payments", "payment", "returns", "return", "inventory", "stock"}
# Stored values that are also everyday words ("Each" is a unit of measure, but
# "customers in each state" is not a filter). They never bind on their own; the
# planner can still use them when the question really means the value.
_COMMON_WORDS = {"each", "all", "any", "none", "other", "others", "both", "every", "per", "total", "unknown", "n a",
                 "na", "yes", "no"}
_value_cache: Dict[Tuple[str, str, str, int], List[str]] = {}


def clear_entity_cache() -> None:
    """Clear safe value lookups after a seed, schema refresh, or mutation."""
    _value_cache.clear()
    from . import value_index
    value_index.clear()


def forget_table(table: str) -> None:
    """Reload one table's values after its rows changed."""
    for key in [k for k in _value_cache if k[1] == table]:
        _value_cache.pop(key, None)


@dataclass
class EntityResolution:
    filters: List[FilterSpec] = field(default_factory=list)
    matched_values: List[str] = field(default_factory=list)

    def render(self) -> str:
        if not self.filters:
            return "LIVE VALUE RESOLUTION: no unambiguous business values were found."
        lines = ["LIVE VALUE RESOLUTION (these filters are mandatory):"]
        for item in self.filters:
            lines.append(f"- {item.table}.{item.column} = {item.value!r}")
        return "\n".join(lines)


def _load_values(conn, table: str, column: str, max_values: int, row_estimate: int = -1) -> List[str]:
    """Distinct string values for one allowlisted column, cached per engine."""
    key = (str(conn.engine.url), table, column, max_values)
    values = _value_cache.get(key)
    if values is not None:
        return values
    values = None
    if conn.engine.dialect.name == "postgresql" and row_estimate > _LARGE_TABLE_ROWS:
        # most_common_vals is NULL for near-unique columns, which are poor
        # filter candidates anyway; n_distinct > max_values is skipped too.
        row = conn.execute(text(
            "SELECT n_distinct, most_common_vals::text::text[] AS vals FROM pg_stats "
            "WHERE schemaname = current_schema() AND tablename = :t AND attname = :c"
        ), {"t": table, "c": column}).mappings().first()
        if row is None:
            values = None
        elif row["n_distinct"] is not None and 0 < row["n_distinct"] and row["n_distinct"] > max_values:
            values = []
        else:
            values = [v for v in (row["vals"] or []) if isinstance(v, str)][:max_values]
    if values is None:
        statement = text(f'SELECT DISTINCT "{column}" AS value FROM "{table}" '
                         f'WHERE "{column}" IS NOT NULL LIMIT :limit')
        values = [v for v in conn.execute(statement, {"limit": max_values}).scalars().all() if isinstance(v, str)]
    _value_cache[key] = values
    return values


def warm_value_cache(snapshot: SchemaSnapshot, max_values: int = 250) -> int:
    """Pre-load value lists for every allowlisted column; returns columns loaded."""
    loaded = 0
    try:
        with readonly_session() as conn:
            for table, column in _candidate_columns(snapshot, list(snapshot.tables)):
                if _IDENTIFIER.fullmatch(table) and _IDENTIFIER.fullmatch(column):
                    _load_values(conn, table, column, max_values, snapshot.tables[table].row_count)
                    loaded += 1
    except Exception:
        pass
    return loaded


def _is_text_column(type_name: str) -> bool:
    low = type_name.lower()
    return any(token in low for token in ("char", "text", "string", "varchar"))


def _candidate_columns(snapshot: SchemaSnapshot, selected: Sequence[str]) -> List[Tuple[str, str]]:
    from .semantic_layer import get_layer
    candidates: List[Tuple[str, str]] = []
    for table_name in selected:
        table = snapshot.tables.get(table_name)
        if not table:
            continue
        catalog = metadata_for(table_name)
        spec = get_layer().table(table_name)
        unlinked = spec.unlinked if spec else frozenset()
        enum_columns = set((catalog.enums if catalog else {}).keys())
        for column in table.columns:
            name = column.name.lower()
            if name in unlinked:
                continue
            if name in SENSITIVE_COLUMNS or name in _DIRECT_IDENTIFIER_COLUMNS or name.endswith("_id"):
                continue
            if _is_text_column(column.type) or column.name in enum_columns:
                candidates.append((table_name, column.name))
    return candidates


def bind_planned_filters(filters: Sequence[FilterSpec], snapshot: SchemaSnapshot, selected: Sequence[str],
                         resolved: Sequence[FilterSpec] = ()) -> None:
    """Bind an LLM-planned business field to the best safe live column.

    This is useful when a user supplies a value absent from the data ("Books"
    in a database without that category): the generated SQL should still query
    the right column and honestly return no rows, not silently drop the filter.

    Evidence, strongest first: the value was found in a column by live value
    linking (``resolved``); the value is one of a column's declared enum values;
    the field's words name the column. Every approved table is a candidate (the
    right one may not be retrieved yet: "4 yr Degree" lives in demographics
    when the question is about customers); retrieved tables get a small bonus.
    Words that match only a column's description are too weak on their own.
    """
    found = {}
    for r in resolved:
        if r.table and r.column:
            for v in (r.value if isinstance(r.value, (list, tuple)) else [r.value]):
                found.setdefault(_normalize(str(v)), (r.table, r.column))
    for item in filters:
        if item.table or item.column or item.source != "structured_plan":
            continue
        requested = set(_normalize(item.field).split())
        if not requested:
            continue
        # Candidates are text/enum columns, so only text-value filters may bind.
        # A date bound or number (e.g. order_date > '2024-01-01') must never be
        # attached to an unrelated text column such as warehouse_code.
        if not _is_text_value_filter(item):
            continue
        values = [_normalize(str(v)) for v in (item.value if isinstance(item.value, (list, tuple)) else [item.value])]
        hit = next((found[v] for v in values if v in found), None)
        if hit:
            item.table, item.column = hit
            item.field = f"{hit[0]}.{hit[1]}"
            item.source = "planned_field_binding"
            continue
        ranked = []
        selected_set = set(selected)
        for table, column in _candidate_columns(snapshot, list(snapshot.tables)):
            prefix = get_settings().TABLE_PREFIX or ""
            table_terms = set(_normalize(table.removeprefix(prefix) if prefix else table).split())
            column_terms = set(_normalize(column).split())
            meta = metadata_for(table)
            description_terms = set()
            enum_values = set()
            if meta:
                description_terms = set(_normalize(meta.columns.get(column, "")).split())
                enum_values = {_normalize(str(v)) for v in meta.enums.get(column, [])}
            value_hits = sum(1 for v in values if v and v in enum_values)
            name_hits = len(requested & column_terms)
            description_hits = len(requested & description_terms)
            if not (value_hits or name_hits or description_hits >= 2):
                continue  # a table name or one description word does not identify the column
            score = (10 * value_hits + 5 * name_hits + 3 * len(requested & table_terms) + description_hits
                     + (2 if table in selected_set else 0))
            ranked.append((score, table, column))
        if ranked:
            _, table, column = sorted(ranked, reverse=True)[0]
            item.table, item.column = table, column
            item.field = f"{table}.{column}"
            item.source = "planned_field_binding"


_DATE_LIKE = re.compile(r"^\d{4}(?:-\d{1,2}(?:-\d{1,2})?)?(?:[ T].*)?$")


def _is_text_value_filter(item: FilterSpec) -> bool:
    op = str(item.operator or "").strip().lower()
    if op not in {"=", "==", "eq", "equals", "in", "like", "ilike", "contains", "!=", "<>", "not in"}:
        return False
    values = item.value if isinstance(item.value, (list, tuple)) else [item.value]
    for value in values:
        if isinstance(value, bool) or isinstance(value, (int, float)):
            return False
        text = str(value or "").strip()
        if not text or _DATE_LIKE.match(text) or re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            return False
    return True


def _normalize(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def resolve_entities(question: str, snapshot: SchemaSnapshot, selected: Sequence[str], max_values: int = 250) -> EntityResolution:
    """Find exact phrase matches in allowlisted business-value columns.

    Dynamic identifiers originate solely from SQLAlchemy reflection and are
    additionally checked before quoting. Values are never interpolated into a
    query; this lookup is read-only and the resolved value is passed as a bound
    parameter.
    """
    question_normalized = _normalize(question)
    if not question_normalized:
        return EntityResolution()
    matches: List[Tuple[int, int, str, str, str]] = []
    spans: List[Tuple[int, int]] = []  # where exact value matches sit in the question

    def collect(columns: Sequence[Tuple[str, str]]) -> None:
        with readonly_session() as conn:
            for table, column in columns:
                if not _IDENTIFIER.fullmatch(table) or not _IDENTIFIER.fullmatch(column):
                    continue
                table_info = snapshot.tables.get(table)
                values = _load_values(conn, table, column, max_values, table_info.row_count if table_info else -1)
                for raw in values:
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    normalized = _normalize(raw)
                    if normalized in _METRIC_WORDS or normalized in _COMMON_WORDS:
                        continue
                    found = (re.search(rf"(?<![a-z0-9]){re.escape(normalized)}(?![a-z0-9])", question_normalized)
                             if len(normalized) >= 3 else None)
                    if found:
                        spans.append(found.span())
                        table_terms = set(_normalize(table.removeprefix("dg_")).split())
                        column_terms = set(_normalize(column).split())
                        relevance = sum(1 for term in table_terms | column_terms if term in question_normalized.split())
                        matches.append((len(normalized), relevance, table, column, raw))

    try:
        collect(_candidate_columns(snapshot, selected))
        # Lexical schema retrieval may not select the category table for a
        # phrase like "Books".  A bounded second pass over safe value columns
        # lets a real database value repair that miss; its table is then added
        # to the generation context by the graph.
        if not matches:
            remaining = [name for name in snapshot.tables if name not in selected]
            collect(_candidate_columns(snapshot, remaining))
        synonym_hits = _synonym_matches(question_normalized, snapshot, spans, max_values)
    except Exception:
        return EntityResolution()

    # Prefer longer, more specific values and never bind the same value twice.
    resolution = EntityResolution()
    by_value = {}
    for match in matches:
        by_value.setdefault(match[4].lower(), []).append(match)
    for value_key, value_matches in by_value.items():
        ranked = sorted(value_matches, reverse=True)
        best = ranked[0]
        # A value shared by unrelated columns (for example "pending") must
        # not become two mandatory predicates.  Prefer the table/column named
        # in the request; otherwise leave a true tie to the SQL planner.
        if len(ranked) > 1 and ranked[0][1] == ranked[1][1] and (ranked[0][2], ranked[0][3]) != (ranked[1][2], ranked[1][3]):
            continue
        _, _, table, column, value = best
        resolution.filters.append(FilterSpec(
            field=f"{table}.{column}", operator="equals", value=value,
            table=table, column=column, source="entity_resolution",
        ))
        resolution.matched_values.append(value)
    # A layer phrase names its column, so it is never ambiguous across columns
    # the way a raw value can be ("male" and "married" are both stored as 'M').
    bound = {(f.table, f.column, f.value) for f in resolution.filters}
    for _, _, table, column, value in synonym_hits:
        if (table, column, value) in bound:
            continue
        bound.add((table, column, value))
        resolution.filters.append(FilterSpec(
            field=f"{table}.{column}", operator="equals", value=value,
            table=table, column=column, source="entity_resolution",
        ))
        resolution.matched_values.append(value)
    return resolution


def _synonym_matches(question_normalized: str, snapshot: SchemaSnapshot, exact_spans: Sequence[Tuple[int, int]],
                     max_values: int) -> List[Tuple[int, int, str, str, str]]:
    """Stored values named by a phrase from the semantic layer's value_synonyms.

    "widowed customers" -> customer_demographics.cd_marital_status = 'W';
    "in Texas" -> customer_address.ca_state = 'TX'. A phrase inside an exact
    value match does not count ("single family" is a location type, not
    marital status 'S'); of overlapping phrases the longest wins ("West
    Virginia" over "Virginia"). The stored value must exist in the live column.
    """
    from .semantic_layer import get_layer
    layer = get_layer()
    found: List[Tuple[int, int, int, str, str, str]] = []  # (start, end, length, table, column, value)
    for table in snapshot.tables:
        spec = layer.table(table)
        if spec is None or not spec.value_synonyms:
            continue
        allowed = {column for _, column in _candidate_columns(snapshot, [table])}
        for column, mapping in spec.value_synonyms.items():
            if column not in allowed:
                continue
            for stored, phrases in mapping.items():
                for phrase in phrases:
                    norm = _normalize(phrase)
                    if not norm:
                        continue
                    for hit in re.finditer(rf"(?<![a-z0-9]){re.escape(norm)}(?![a-z0-9])", question_normalized):
                        start, end = hit.span()
                        if any(start < e and s < end for s, e in exact_spans):
                            continue
                        found.append((start, end, end - start, table, column, stored))
    kept: List[Tuple[int, int, int, str, str, str]] = []
    for item in sorted(found, key=lambda f: -f[2]):
        if not any(item[0] < k[1] and k[0] < item[1] for k in kept if k[2] > item[2]):
            kept.append(item)
    if not kept:
        return []
    out: List[Tuple[int, int, str, str, str]] = []
    with readonly_session() as conn:
        for _, _, length, table, column, stored in kept:
            info = snapshot.tables.get(table)
            values = _load_values(conn, table, column, max_values, info.row_count if info else -1)
            if values and stored not in values:
                continue  # the layer names a value this database does not hold
            out.append((length, 1, table, column, stored))
    return out


def unknown_filter_values(filters: Sequence[FilterSpec], snapshot: SchemaSnapshot,
                          question: str = "") -> List[Tuple[FilterSpec, List[str]]]:
    """Planned equality filters whose value does not exist in the live column.

    Returns (filter, suggestions). Running such a query would return an empty
    or zero answer that looks authoritative ("count = 0"); the caller asks the
    user instead. Values resolved from the data itself are never flagged.
    """
    import difflib
    flagged: List[Tuple[FilterSpec, List[str]]] = []
    candidates = [f for f in filters if f.table and f.column and f.source in ("structured_plan", "planned_field_binding")
                  and _is_text_value_filter(f)]
    if not candidates:
        return flagged
    try:
        with readonly_session() as conn:
            for item in candidates:
                table = snapshot.tables.get(item.table)
                if table is None or not (_IDENTIFIER.fullmatch(item.table) and _IDENTIFIER.fullmatch(item.column)):
                    continue
                values = _load_values(conn, item.table, item.column, 250, table.row_count)
                if not values:
                    continue  # unknown cardinality: let the query decide
                wanted = item.value if isinstance(item.value, (list, tuple)) else [item.value]
                # Only values the user actually typed: a planner-invented value
                # (a column reference or SQL fragment) is not the user's request.
                asked = f" {_normalize(question)} "
                wanted = [w for w in wanted if _normalize(str(w)) and f" {_normalize(str(w))} " in asked]
                lowered = {v.lower(): v for v in values}
                missing = [str(w) for w in wanted if str(w).strip().lower() not in lowered]
                if not missing:
                    continue
                close = difflib.get_close_matches(missing[0].lower(), list(lowered), n=3, cutoff=0.6)
                flagged.append((item, [lowered[c] for c in close] or values[:5]))
    except Exception:
        return []
    return flagged

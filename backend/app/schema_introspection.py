"""Database metadata extraction + foreign-key join graph.

Inspects the live database (SQLAlchemy reflection) so the app never assumes
an unknown schema. Builds:
  - TableInfo: columns with types, nullability, pk/fk flags, row estimates
  - JoinGraph: undirected graph of FK edges for join-path planning
  - a version hash of tables/columns/FKs, used in cache keys

Row data is never sampled: samples were unused by prompts and copied personal
data into process memory. On PostgreSQL, row counts come from one catalog
query (pg_class.reltuples) rather than a COUNT(*) scan per table.
"""
import hashlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Set

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from .logging_config import log


@dataclass
class ColumnInfo:
    name: str
    type: str
    nullable: bool
    is_pk: bool = False
    is_fk: bool = False
    fk_target: Optional[str] = None  # "table.column"
    samples: List[str] = field(default_factory=list)


@dataclass
class TableInfo:
    name: str
    columns: List[ColumnInfo]
    primary_keys: List[str] = field(default_factory=list)
    foreign_keys: List[Dict] = field(default_factory=list)  # {cols, referred_table, referred_cols}
    row_count: int = -1

    @property
    def column_names(self) -> List[str]:
        return [c.name for c in self.columns]

    def describe(self) -> str:
        size = f", ~{self.row_count} rows" if self.row_count >= 0 else ""
        lines = [f"TABLE {self.name} ({len(self.columns)} cols{size})"]
        for c in self.columns:
            flags = []
            if c.is_pk:
                flags.append("PK")
            if c.is_fk:
                flags.append(f"FK->{c.fk_target}")
            lines.append(f"  - {c.name}: {c.type}{' NULL' if c.nullable else ' NOT NULL'} {' '.join(flags)}".rstrip())
        return "\n".join(lines)


@dataclass
class SchemaSnapshot:
    tables: Dict[str, TableInfo]
    join_edges: List[Tuple[str, str, str, str]]  # (t1, c1, t2, c2)
    version: str = ""

    def table_names(self) -> List[str]:
        return list(self.tables.keys())


def compute_schema_version(tables: Dict[str, "TableInfo"], edges: List[Tuple[str, str, str, str]]) -> str:
    parts = []
    for name in sorted(tables):
        parts.append(name + "(" + ",".join(f"{c.name}:{c.type}" for c in tables[name].columns) + ")")
    parts.extend(".".join(edge) for edge in sorted(edges))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _estimated_row_counts(engine: Engine, names: List[str]) -> Dict[str, int]:
    """Row estimates without scanning tables."""
    if not names:
        return {}
    try:
        with engine.connect() as conn:
            if engine.dialect.name == "postgresql":
                rows = conn.execute(text(
                    "SELECT c.relname, c.reltuples::bigint FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = current_schema() AND c.relkind IN ('r', 'p', 'v', 'm')"
                )).all()
                wanted = set(names)
                # reltuples is -1 for a table that was never analyzed.
                return {name: int(count) for name, count in rows if name in wanted and count is not None and count >= 0}
            # SQLite (local development and tests): tables are small.
            return {name: int(conn.execute(text(f'SELECT COUNT(*) FROM "{name}"')).scalar() or 0) for name in names}
    except Exception as e:
        log.warning("row count estimate failed: %s", e)
        return {}


class SchemaTooLarge(RuntimeError):
    pass


def extract_schema(engine: Engine, sample_size: int = 0, table_prefix: str = "",
                   only: Optional[Set[str]] = None, max_tables: int = 0) -> SchemaSnapshot:
    """Reflect tables. ``only`` limits reflection to approved tables (the semantic
    layer's list), so a warehouse with thousands of tables costs the same as a small
    one; ``max_tables`` fails loudly instead of scanning an unbounded schema."""
    insp = inspect(engine)
    tables: Dict[str, TableInfo] = {}
    edges: List[Tuple[str, str, str, str]] = []

    # Filter before any per-table work. Shared databases may contain
    # thousands of unrelated tables and must not be scanned by this service.
    names = [n for n in insp.get_table_names() if not table_prefix or n.startswith(table_prefix)]
    if only is not None:
        names = [n for n in names if n in only]
    if max_tables and len(names) > max_tables:
        raise SchemaTooLarge(f"{len(names)} tables to reflect exceeds MAX_REFLECT_TABLES={max_tables}; "
                             "approve tables in the semantic layer instead")
    row_counts = _estimated_row_counts(engine, names)
    for tname in sorted(names):
        cols_raw = insp.get_columns(tname)
        pk_raw = insp.get_pk_constraint(tname) or {}
        pk_cols = set(pk_raw.get("constrained_columns", []) or [])
        fk_raw = insp.get_foreign_keys(tname)
        fk_map: Dict[str, str] = {}
        for fk in fk_raw:
            ref_table = fk.get("referred_table")
            for lc, rc in zip(fk.get("constrained_columns", []), fk.get("referred_columns", [])):
                fk_map[lc] = f"{ref_table}.{rc}"
                edges.append((tname, lc, ref_table or "", rc))
        tinfo = TableInfo(
            name=tname,
            columns=[
                ColumnInfo(
                    name=c["name"],
                    type=str(c["type"]),
                    nullable=bool(c.get("nullable", True)),
                    is_pk=c["name"] in pk_cols,
                    is_fk=c["name"] in fk_map,
                    fk_target=fk_map.get(c["name"]),
                )
                for c in cols_raw
            ],
            primary_keys=sorted(pk_cols),
            foreign_keys=[
                {"cols": fk.get("constrained_columns"), "referred_table": fk.get("referred_table"),
                 "referred_cols": fk.get("referred_columns")}
                for fk in fk_raw
            ],
            row_count=row_counts.get(tname, -1),
        )
        tables[tname] = tinfo
    log.info("extracted schema: %d tables", len(tables))
    return SchemaSnapshot(tables=tables, join_edges=edges, version=compute_schema_version(tables, edges))


def find_join_path(snapshot: SchemaSnapshot, source: str, target: str, max_depth: int = 4) -> List[Tuple[str, str, str, str]]:
    """BFS over join graph to find a join path between two tables."""
    from collections import deque
    adj: Dict[str, List[Tuple[str, Tuple[str, str, str, str]]]] = {}
    for t1, c1, t2, c2 in snapshot.join_edges:
        adj.setdefault(t1, []).append((t2, (t1, c1, t2, c2)))
        adj.setdefault(t2, []).append((t1, (t1, c1, t2, c2)))
    if source == target:
        return []
    q = deque([(source, [])])
    seen = {source}
    while q:
        node, path = q.popleft()
        if len(path) >= max_depth:
            continue
        for nxt, edge in adj.get(node, []):
            if nxt in seen:
                continue
            npath = path + [edge]
            if nxt == target:
                return npath
            seen.add(nxt)
            q.append((nxt, npath))
    return []


def render_join_graph(snapshot: SchemaSnapshot) -> str:
    lines = ["JOIN GRAPH:"]
    for t1, c1, t2, c2 in snapshot.join_edges:
        lines.append(f"  {t1}.{c1} -> {t2}.{c2}")
    return "\n".join(lines)


def catalog_fingerprint(engine: Engine, names) -> Optional[str]:
    """Cheap digest of the columns and constraints of ``names`` from pg_catalog.

    Used to decide whether a full re-reflection is needed: the snapshot refreshes
    when the catalog changes, not merely because a timer expired. None when not
    available (non-Postgres), which means "reflect again".
    """
    if engine.dialect.name != "postgresql" or not names:
        return None
    from sqlalchemy import text as _text
    sql = _text("""
        SELECT md5(coalesce(string_agg(x, ',' ORDER BY x), '')) FROM (
          SELECT c.relname || '.' || a.attname || ':' || format_type(a.atttypid, a.atttypmod) AS x
          FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
          JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE n.nspname = current_schema() AND c.relname = ANY(:names) AND a.attnum > 0 AND NOT a.attisdropped
          UNION ALL
          SELECT c.relname || '#' || con.conname || ':' || pg_get_constraintdef(con.oid)
          FROM pg_constraint con JOIN pg_class c ON c.oid = con.conrelid
          JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE n.nspname = current_schema() AND c.relname = ANY(:names)
        ) t""")
    try:
        with engine.connect() as conn:
            return conn.execute(sql, {"names": sorted(names)}).scalar()
    except Exception:
        return None

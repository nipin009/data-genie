"""Tables people create, fill, edit and delete from the Data page.

They live in their own Postgres schema (``USER_TABLES_SCHEMA``), apart from the
main dataset, and are listed in a registry table there. Every operation looks
its table up in that registry first, so nothing here can reach the dataset,
chat history or any other table. Identifiers are validated and quoted, values
are always bound parameters, and DDL commits together with its registry row.

Each table gets an automatic ``id`` key, used to edit and delete single rows.
Created tables are merged into the schema snapshot (``merge_into``), so
questions can use them and join them to the dataset; generated SQL stays
read-only and goes through the same validation as before.
"""
import csv
import hashlib
import io
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

import sqlalchemy as sa

from .config import get_settings
from .db import get_engine, get_mutation_engine, is_postgres
from .guardrails.policy import get_policy
from .logging_config import log

REGISTRY = "datagenie_user_tables"
ID = "id"
MAX_TABLES, MAX_COLUMNS, MAX_ROWS, MAX_IMPORT_ROWS, MAX_TEXT = 100, 40, 200_000, 10_000, 4000
TYPES: Dict[str, Any] = {"text": sa.Text(), "integer": sa.BigInteger(), "decimal": sa.Numeric(20, 6),
                         "date": sa.Date(), "boolean": sa.Boolean()}
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
# Words that would need quoting in SQL; the model writes unquoted names.
_RESERVED = frozenset("""all analyse analyze and any array as asc asymmetric authorization between both case cast check
collate column constraint create cross current_date current_time current_timestamp current_user default deferrable desc
distinct do else end except false fetch for foreign freeze from full grant group having ilike in initially inner
intersect into is isnull join lateral leading left like limit localtime natural not notnull null offset on only or order
outer overlaps placing primary references returning right select session_user similar some symmetric table tablesample
then to trailing true union unique user using variadic verbose when where window with""".split())


class TableError(ValueError):
    """A request that cannot be done; the message is shown to the user.

    ``private`` ends the message with values from the table: the person sees them, a model never does.
    """
    def __init__(self, message: str, private: str = "") -> None:
        super().__init__(message + private)
        self.public, self.private = message, private


class NotFound(TableError):
    pass


class NotAllowed(TableError):
    pass


@dataclass(frozen=True)
class UserTable:
    name: str
    owner: str
    description: str
    columns: Tuple[Tuple[str, str], ...]  # (name, type)
    updated_at: str

    def type_of(self, column: str) -> str:
        for name, kind in self.columns:
            if name == column:
                return kind
        raise TableError(f"There is no column named {column!r} in {self.name}.")


# ---- plumbing --------------------------------------------------------------------------
def enabled() -> bool:
    flag = get_settings().USER_TABLES_ENABLED
    return get_settings().APP_ENV != "production" if flag is None else flag


def _schema(engine) -> Optional[str]:
    return get_settings().USER_TABLES_SCHEMA if is_postgres(engine) else None


def _registry(engine) -> sa.Table:
    return sa.Table(REGISTRY, sa.MetaData(), sa.Column("name", sa.Text, primary_key=True),
                    sa.Column("owner", sa.Text, nullable=False), sa.Column("description", sa.Text, nullable=False),
                    sa.Column("columns", sa.Text, nullable=False), sa.Column("updated_at", sa.Text, nullable=False),
                    schema=_schema(engine))


def _sql_table(engine, table: UserTable) -> sa.Table:
    key = sa.Column(ID, sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True)
    return sa.Table(table.name, sa.MetaData(), key, *[sa.Column(n, TYPES[t]) for n, t in table.columns],
                    schema=_schema(engine))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prepare(engine) -> None:
    """The schema and registry, created on first write."""
    with engine.begin() as conn:
        schema = _schema(engine)
        if schema:
            conn.execute(sa.schema.CreateSchema(schema, if_not_exists=True))
        _registry(engine).create(conn, checkfirst=True)


def _from_row(row) -> UserTable:
    return UserTable(row.name, row.owner, row.description, tuple((c[0], c[1]) for c in json.loads(row.columns)),
                     row.updated_at)


def all_tables(engine=None) -> List[UserTable]:
    engine = engine or get_mutation_engine()
    if not sa.inspect(engine).has_table(REGISTRY, schema=_schema(engine)):
        return []
    registry = _registry(engine)
    with engine.connect() as conn:
        return [_from_row(r) for r in conn.execute(sa.select(registry).order_by(registry.c.name))]


def _get(conn, engine, name: str, lock: bool = False) -> UserTable:
    registry = _registry(engine)
    query = sa.select(registry).where(registry.c.name == name)
    row = conn.execute(query.with_for_update() if lock else query).first()
    if row is None:
        raise NotFound(f"There is no table named {name!r} that you created here.")
    return _from_row(row)


def get(name: str) -> UserTable:
    engine = get_mutation_engine()
    if not sa.inspect(engine).has_table(REGISTRY, schema=_schema(engine)):
        raise NotFound(f"There is no table named {name!r} that you created here.")
    with _read(engine) as conn:
        return _get(conn, engine, name)


def can_edit(table: UserTable, principal: str, role: str) -> bool:
    return role in ("admin", "local") or table.owner == principal


def _editable(conn, engine, name: str, principal: str, role: str) -> UserTable:
    table = _get(conn, engine, name, lock=True)
    if not can_edit(table, principal, role):
        raise NotAllowed("Only the person who created this table, or an admin, can change it.")
    return table


@dataclass
class _Transaction:
    conn: Any
    rehearsal: bool
    changed: List[Tuple[bool, Optional[str]]] = field(default_factory=list)


_active: ContextVar[Optional[_Transaction]] = ContextVar("user_tables_transaction", default=None)


class _Rehearsed(Exception):
    pass


@contextmanager
def transaction(rehearsal: bool = False) -> Iterator[None]:
    """Run several operations as one: all of them are saved, or none.

    A rehearsal runs them for real, so every check and count is exact, and then
    rolls back: nothing is saved.
    """
    engine = get_mutation_engine()
    _prepare(engine)
    try:
        with engine.begin() as conn:
            if not is_postgres(engine):
                conn.exec_driver_sql("BEGIN")  # the sqlite driver would otherwise commit CREATE TABLE at once
            current = _Transaction(conn, rehearsal)
            token = _active.set(current)
            try:
                yield
            finally:
                _active.reset(token)
            if rehearsal:
                raise _Rehearsed()
    except _Rehearsed:
        return
    if current.changed:
        structure = any(s for s, _ in current.changed)
        for table in dict.fromkeys(t for _, t in current.changed):
            _changed(structure, table)


@contextmanager
def _begin(engine) -> Iterator[Any]:
    current = _active.get()
    if current is not None:
        yield current.conn
        return
    with engine.begin() as conn:
        yield conn


@contextmanager
def _read(engine) -> Iterator[Any]:
    """Reads inside a transaction see its unsaved changes."""
    current = _active.get()
    if current is not None:
        yield current.conn
        return
    with engine.connect() as conn:
        yield conn


def _touch(conn, engine, table: str, **values) -> None:
    registry = _registry(engine)
    conn.execute(sa.update(registry).where(registry.c.name == table).values(updated_at=_now(), **values))


def _changed(structure: bool, table: Optional[str] = None) -> None:
    """Make the next question see the change (once it is saved)."""
    current = _active.get()
    if current is not None:
        current.changed.append((structure, table))
        return
    from .cache import bump_data_epoch
    if structure:
        from .graph import reset_schema_cache
        reset_schema_cache()
    else:
        from .entity_resolution import forget_table
        forget_table(table or "")
    bump_data_epoch()


# ---- names, types and values -----------------------------------------------------------
def slug(text: str) -> str:
    """'Monthly Budget ($)' -> 'monthly_budget'."""
    out = re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")
    if out and not out[0].isalpha():
        out = f"n_{out}"
    return out[:48].rstrip("_")


def _check_name(what: str, name: str) -> str:
    if not _NAME.match(name or ""):
        raise TableError(f"The {what} name {name!r} must start with a letter and use only lowercase letters, "
                         f"numbers and underscores (48 characters at most).")
    if name in _RESERVED:
        raise TableError(f"{name!r} is a reserved SQL word. Try {name + '_name'!r} instead.")
    return name


def _check_table_name(conn, engine, name: str) -> str:
    _check_name("table", name)
    if name.startswith(("datagenie_", "pg_", "sqlite_")):
        raise TableError(f"Table names cannot start with {name.split('_')[0] + '_'!r}.")
    inspector = sa.inspect(conn)
    taken = set(inspector.get_table_names()) | set(inspector.get_view_names())
    if _schema(engine):
        taken |= set(inspector.get_table_names(schema=get_settings().ANALYTICS_SCHEMA))
        taken |= set(inspector.get_table_names(schema=_schema(engine)))
    from .semantic_layer import get_layer
    layer = get_layer()
    if name in taken or name in layer.tables or name in {layer.physical(t) for t in layer.tables}:
        raise TableError(f"A table named {name!r} already exists. Please choose another name.")
    return name


def _check_columns(columns: Sequence[Tuple[str, str]]) -> Tuple[Tuple[str, str], ...]:
    if not columns:
        raise TableError("A table needs at least one column.")
    if len(columns) > MAX_COLUMNS:
        raise TableError(f"A table can have at most {MAX_COLUMNS} columns.")
    seen = set()
    for name, kind in columns:
        _check_name("column", name)
        if name == ID:
            raise TableError("'id' is added automatically; please name your column something else.")
        if name in seen:
            raise TableError(f"The column {name!r} is listed twice.")
        if kind not in TYPES:
            raise TableError(f"Unknown column type {kind!r}. Use one of: {', '.join(TYPES)}.")
        seen.add(name)
    return tuple((n, t) for n, t in columns)


_TRUE, _FALSE = {"true", "yes", "y", "1", "t"}, {"false", "no", "n", "0", "f"}


def _number(text: str) -> Decimal:
    value = Decimal(re.sub(r"[,$€£₹\s]", "", text))
    if not value.is_finite():
        raise ValueError("not a finite number")
    return value


def convert(value: Any, kind: str) -> Any:
    """One cell to its column type; empty is NULL. Raises ValueError when it does not fit."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if kind == "text":
        text = str(value)
        if len(text) > MAX_TEXT:
            raise ValueError(f"text is longer than {MAX_TEXT} characters")
        if "\x00" in text:
            raise ValueError("text contains a NUL character")
        return text
    text = str(value).strip()
    if kind == "boolean":
        if text.lower() in _TRUE:
            return True
        if text.lower() in _FALSE:
            return False
        raise ValueError("expected yes or no")
    if kind == "date":
        return _date(text)
    try:
        number = _number(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("expected a number") from exc
    if kind == "integer":
        if number != number.to_integral_value():
            raise ValueError("expected a whole number")
        if abs(number) >= 2 ** 63:
            raise ValueError("number is too large")
        return int(number)
    if abs(number) >= Decimal(10) ** 14:
        raise ValueError("number is too large")
    return number


def _date(text: str) -> date:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        raise ValueError("expected a date like 2026-12-31") from None


def _convert_row(table: UserTable, values: Dict[str, Any], where: str = "") -> Dict[str, Any]:
    out = {}
    for column, value in values.items():
        kind = table.type_of(column)
        try:
            out[column] = convert(value, kind)
        except ValueError as exc:
            raise TableError(f"{where}{column}: {exc}, got {str(value)[:60]!r}.") from exc
    return out


def _json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value.isoformat() if isinstance(value, (date, datetime)) else value


# ---- CSV -------------------------------------------------------------------------------
def parse_csv(text: str) -> Tuple[List[str], List[List[str]]]:
    """Header and rows of pasted or uploaded CSV/TSV (comma, tab or semicolon separated)."""
    text = (text or "").lstrip("\ufeff")
    first = text.split("\n", 1)[0]
    delimiter = max(",\t;", key=first.count)
    try:
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
    except csv.Error as exc:
        raise TableError(f"The CSV could not be read: {exc}") from exc
    if not rows:
        raise TableError("The CSV is empty.")
    header, body = [h.strip() for h in rows[0]], rows[1:]
    if len(body) > MAX_IMPORT_ROWS:
        raise TableError(f"The CSV has {len(body):,} rows; at most {MAX_IMPORT_ROWS:,} can be imported at once.")
    for i, row in enumerate(body, start=2):
        if len(row) > len(header):
            raise TableError(f"Line {i} has {len(row)} values but the header has {len(header)} columns.")
        row.extend([""] * (len(header) - len(row)))
    return header, body


def infer_columns(header: Sequence[str], rows: Sequence[Sequence[str]]) -> List[Tuple[str, str]]:
    """Column names (cleaned) and the narrowest type every value fits."""
    names: List[str] = []
    for i, title in enumerate(header):
        name = slug(title) or f"column_{i + 1}"
        if name == ID or name in _RESERVED:
            name = f"{'row' if name == ID else name}_{'id' if name == ID else 'name'}"
        base, n = name, 2
        while name in names:
            name, n = f"{base[:44]}_{n}", n + 1
        names.append(name)
    out = []
    for i, name in enumerate(names):
        values = [r[i].strip() for r in rows if r[i].strip()]
        kind = "text"
        # Codes such as zip "00501" keep their leading zeros: they are text, not numbers.
        padded = any(re.match(r"^0\d", v) for v in values)
        for candidate in ("integer", "decimal", "date", "boolean"):
            if not values or (padded and candidate in ("integer", "decimal")):
                continue
            try:
                for v in values:
                    convert(v, candidate)
                kind = candidate
                break
            except ValueError:
                continue
        out.append((name, kind))
    return out


# ---- operations ------------------------------------------------------------------------
def _insert(conn, engine, table: UserTable, rows: List[Dict[str, Any]]) -> int:
    if not rows:
        return 0
    if len(rows) > MAX_IMPORT_ROWS:
        raise TableError(f"At most {MAX_IMPORT_ROWS:,} rows can be added at once.")
    target = _sql_table(engine, table)
    have = conn.execute(sa.select(sa.func.count()).select_from(target)).scalar() or 0
    if have + len(rows) > MAX_ROWS:
        raise TableError(f"A table can hold at most {MAX_ROWS:,} rows.")
    blank = {n: None for n, _ in table.columns}
    many = len(rows) > 1
    values = [{**blank, **_convert_row(table, r, f"Row {i}, " if many else "")} for i, r in enumerate(rows, start=1)]
    current = _active.get()
    if current is None or not current.rehearsal:  # a rehearsed insert would use up row numbers
        conn.execute(sa.insert(target), values)
    return len(rows)


def create(name: str, columns: Sequence[Tuple[str, str]], owner: str, description: str = "",
           rows: Optional[List[Dict[str, Any]]] = None) -> UserTable:
    engine = get_mutation_engine()
    checked = _check_columns(columns)
    if _active.get() is None:
        _prepare(engine)
    with _begin(engine) as conn:
        _check_table_name(conn, engine, name)
        registry = _registry(engine)
        if (conn.execute(sa.select(sa.func.count()).select_from(registry)).scalar() or 0) >= MAX_TABLES:
            raise TableError(f"There can be at most {MAX_TABLES} created tables.")
        table = UserTable(name, owner, " ".join(description.split())[:200], checked, _now())
        _sql_table(engine, table).create(conn)
        conn.execute(sa.insert(registry).values(name=name, owner=owner, description=table.description,
                                                columns=json.dumps(checked), updated_at=table.updated_at))
        _grant_read(conn, engine, name)
        _insert(conn, engine, table, rows or [])
    _changed(structure=True)
    log.info("user table %s created with %d columns, %d rows", name, len(checked), len(rows or []))
    return table


def _grant_read(conn, engine, name: str) -> None:
    """Let the read-only query role see the table when it is a separate role."""
    schema, reader = _schema(engine), get_engine().url.username
    if not schema or not reader or reader == engine.url.username:
        return
    q = conn.dialect.identifier_preparer.quote
    conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA {q(schema)} TO {q(reader)}")
    conn.exec_driver_sql(f"GRANT SELECT ON {q(schema)}.{q(name)} TO {q(reader)}")


def create_from_csv(name: str, text: str, owner: str, description: str = "") -> UserTable:
    header, body = parse_csv(text)
    columns = infer_columns(header, body)
    names = [n for n, _ in columns]
    return create(name, columns, owner, description, [dict(zip(names, r)) for r in body])


def append_csv(name: str, text: str, principal: str, role: str) -> int:
    """Add CSV rows; header names are matched to the table's columns."""
    header, body = parse_csv(text)
    table = get(name)
    known = {n for n, _ in table.columns}
    names = [n for n, _ in infer_columns(header, [])]
    unknown = [h for h, n in zip(header, names) if n not in known]
    if unknown:
        raise TableError(f"The CSV has columns that are not in {name}: {', '.join(unknown)}. "
                         f"Expected: {', '.join(n for n, _ in table.columns)}.")
    return add_rows(name, [dict(zip(names, r)) for r in body], principal, role)


def count(table: UserTable) -> int:
    engine = get_mutation_engine()
    with _read(engine) as conn:
        return conn.execute(sa.select(sa.func.count()).select_from(_sql_table(engine, table))).scalar() or 0


def read_rows(name: str, limit: int = 50, offset: int = 0, sort: str = ID, descending: bool = False) -> Dict[str, Any]:
    engine = get_mutation_engine()
    table = get(name)
    target = _sql_table(engine, table)
    if sort != ID:
        table.type_of(sort)
    order = target.c[sort].desc().nulls_last() if descending else target.c[sort].asc().nulls_last()
    with _read(engine) as conn:
        total = conn.execute(sa.select(sa.func.count()).select_from(target)).scalar() or 0
        found = conn.execute(sa.select(target).order_by(order, target.c[ID]).limit(limit).offset(offset))
        return {"rows": [{k: _json(v) for k, v in r._mapping.items()} for r in found], "total": total}


def add_rows(name: str, rows: List[Dict[str, Any]], principal: str, role: str) -> int:
    engine = get_mutation_engine()
    if not rows:
        raise TableError("There are no rows to add.")
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        added = _insert(conn, engine, table, rows)
        _touch(conn, engine, name)
    _changed(structure=False, table=name)
    return added


def update_row(name: str, row_id: int, values: Dict[str, Any], principal: str, role: str) -> Dict[str, Any]:
    engine = get_mutation_engine()
    if not values:
        raise TableError("There is nothing to change.")
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        target = _sql_table(engine, table)
        done = conn.execute(sa.update(target).where(target.c[ID] == row_id).values(**_convert_row(table, values)))
        if not done.rowcount:
            raise NotFound(f"Row {row_id} no longer exists.")
        row = conn.execute(sa.select(target).where(target.c[ID] == row_id)).one()
        _touch(conn, engine, name)
    _changed(structure=False, table=name)
    return {k: _json(v) for k, v in row._mapping.items()}


def delete_rows(name: str, ids: Sequence[int], principal: str, role: str) -> int:
    engine = get_mutation_engine()
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        target = _sql_table(engine, table)
        done = conn.execute(sa.delete(target).where(target.c[ID].in_(list(ids)))).rowcount
        _touch(conn, engine, name)
    _changed(structure=False, table=name)
    return done


OPERATORS = ("=", "!=", ">", ">=", "<", "<=", "contains", "starts_with", "one_of", "is_empty", "is_not_empty")


def _where(table: UserTable, target: sa.Table, conditions: Sequence[Dict[str, Any]]) -> List[Any]:
    """Row conditions ({column, op, value, values}), all of which must hold. Text ignores upper and lower case."""
    out = []
    for item in conditions:
        name, op = item["column"], item.get("op") or "="
        kind = "integer" if name == ID else table.type_of(name)
        column = target.c[name]
        if op not in OPERATORS:
            raise TableError(f"Unknown comparison {op!r}.")
        if op in ("is_empty", "is_not_empty"):
            empty = sa.or_(column.is_(None), column == "") if kind == "text" else column.is_(None)
            out.append(empty if op == "is_empty" else sa.not_(empty))
            continue
        if op in ("contains", "starts_with"):
            if kind != "text":
                raise TableError(f"{name} is not text, so it cannot be searched with {op!r}.")
            text = sa.func.lower(column)
            wanted = str(item.get("value") or "").lower()
            if not wanted:
                raise TableError(f"No text was given to look for in {name}.")
            out.append(text.contains(wanted, autoescape=True) if op == "contains"
                       else text.startswith(wanted, autoescape=True))
            continue
        raw = item.get("values") or [] if op == "one_of" else [item.get("value")]
        try:
            values = [convert(v, kind) for v in raw]
        except ValueError as exc:
            raise TableError(f"{name}: {exc}, got {str(raw)[:60]}.") from exc
        if not values or any(v is None for v in values):
            raise TableError(f"No value was given to compare {name} with.")
        if kind == "text":
            column, values = sa.func.lower(column), [v.lower() for v in values]
        if op == "one_of":
            out.append(column.in_(values))
        elif op == "!=":
            out.append(sa.or_(column != values[0], column.is_(None)))
        else:
            out.append({"=": column == values[0], ">": column > values[0], ">=": column >= values[0],
                        "<": column < values[0], "<=": column <= values[0]}[op])
    return out


def find_rows(name: str, conditions: Sequence[Dict[str, Any]], limit: int = 8) -> Tuple[List[Dict[str, Any]], int]:
    """(first matching rows, how many match)."""
    engine = get_mutation_engine()
    table = get(name)
    target = _sql_table(engine, table)
    where = _where(table, target, conditions)
    with _read(engine) as conn:
        total = conn.execute(sa.select(sa.func.count()).select_from(target).where(*where)).scalar() or 0
        rows = conn.execute(sa.select(target).where(*where).order_by(target.c[ID]).limit(limit))
        return [{k: _json(v) for k, v in r._mapping.items()} for r in rows], total


def update_where(name: str, conditions: Sequence[Dict[str, Any]], changes: Sequence[Dict[str, Any]],
                 principal: str, role: str) -> int:
    """Change every matching row. Each change is {column, how: set|add|multiply, value}."""
    engine = get_mutation_engine()
    if not changes:
        raise TableError("There is nothing to change.")
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        target = _sql_table(engine, table)
        values: Dict[str, Any] = {}
        for item in changes:
            column, how = item["column"], item.get("how") or "set"
            kind = table.type_of(column)
            if how == "set":
                values.update(_convert_row(table, {column: item.get("value")}))
                continue
            if kind not in ("integer", "decimal") or how not in ("add", "multiply"):
                raise TableError(f"{column} is not a number, so it cannot be increased or decreased.")
            try:
                amount = _number(str(item.get("value")))
            except (InvalidOperation, ValueError) as exc:
                raise TableError(f"{column}: expected a number, got {str(item.get('value'))[:60]!r}.") from exc
            by = sa.literal(amount, sa.Numeric(20, 6))
            result = target.c[column] + by if how == "add" else target.c[column] * by
            values[column] = sa.cast(sa.func.round(result), sa.BigInteger) if kind == "integer" else result
        try:
            done = conn.execute(sa.update(target).where(*_where(table, target, conditions)).values(**values)).rowcount
        except sa.exc.DataError as exc:
            raise TableError("The new value is too large for that column.") from exc
        _touch(conn, engine, name)
    _changed(structure=False, table=name)
    return done


def delete_where(name: str, conditions: Sequence[Dict[str, Any]], principal: str, role: str) -> int:
    engine = get_mutation_engine()
    if not conditions:
        raise TableError("Say which rows to delete, or empty the table instead.")
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        target = _sql_table(engine, table)
        done = conn.execute(sa.delete(target).where(*_where(table, target, conditions))).rowcount
        _touch(conn, engine, name)
    _changed(structure=False, table=name)
    return done


def _change_type(conn, engine, table: UserTable, target: str, column: str, kind: str) -> List[Tuple[str, str]]:
    """New column list after converting every value; one that does not fit stops the change."""
    table.type_of(column)
    columns = list(_check_columns([(n, kind if n == column else t) for n, t in table.columns]))
    old, new = _sql_table(engine, table), _sql_table(engine, replace(table, columns=tuple(columns)))
    converted = []
    for key, value in conn.execute(sa.select(old.c[ID], old.c[column]).where(old.c[column].is_not(None))):
        text = str(_json(value))
        try:
            converted.append({"row": key, "new": convert(text, kind)})
        except ValueError as exc:
            raise TableError(f"{column} cannot become {kind}: a value in it does not fit.",
                             f" Row {key} holds {text[:60]!r} ({exc}).") from exc
    if is_postgres(engine):
        q = conn.dialect.identifier_preparer.quote
        conn.exec_driver_sql(f"{target} ALTER COLUMN {q(column)} TYPE {TYPES[kind].compile(conn.dialect)} USING NULL")
    else:  # sqlite cannot change a type in place
        q = conn.dialect.identifier_preparer.quote
        conn.exec_driver_sql(f"{target} DROP COLUMN {q(column)}")
        conn.exec_driver_sql(f"{target} ADD COLUMN {q(column)} {TYPES[kind].compile(conn.dialect)}")
    if converted:
        conn.execute(sa.update(new).where(new.c[ID] == sa.bindparam("row")).values({column: sa.bindparam("new")}),
                     converted)
    return columns


def _confirmed(name: str, confirm: str) -> None:
    if confirm != name:
        raise TableError(f"To confirm, type the table name exactly: {name}")


def truncate(name: str, confirm: str, principal: str, role: str) -> int:
    """Remove every row; the table and its columns stay."""
    engine = get_mutation_engine()
    _confirmed(name, confirm)
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        target = _sql_table(engine, table)
        removed = conn.execute(sa.select(sa.func.count()).select_from(target)).scalar() or 0
        if _schema(engine):
            conn.exec_driver_sql(f"TRUNCATE {conn.dialect.identifier_preparer.format_table(target)} RESTART IDENTITY")
        else:
            conn.execute(sa.delete(target))
        _touch(conn, engine, name)
    _changed(structure=False, table=name)
    log.info("user table %s truncated (%d rows)", name, removed)
    return removed


def drop(name: str, confirm: str, principal: str, role: str) -> None:
    engine = get_mutation_engine()
    _confirmed(name, confirm)
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        _sql_table(engine, table).drop(conn)
        registry = _registry(engine)
        conn.execute(sa.delete(registry).where(registry.c.name == name))
    _changed(structure=True)
    log.info("user table %s dropped", name)


def alter(name: str, action: str, principal: str, role: str, column: str = "", new_name: str = "",
          kind: str = "", description: str = "") -> UserTable:
    """One structure change: rename, describe, add_column, rename_column, change_type or drop_column."""
    engine = get_mutation_engine()
    get(name)
    with _begin(engine) as conn:
        table = _editable(conn, engine, name, principal, role)
        prep = conn.dialect.identifier_preparer
        target = f"ALTER TABLE {prep.format_table(_sql_table(engine, table))}"
        columns, final = list(table.columns), name
        if action == "describe":
            _touch(conn, engine, name, description=" ".join(description.split())[:200])
        elif action == "rename":
            final = _check_table_name(conn, engine, new_name)
            conn.exec_driver_sql(f"{target} RENAME TO {prep.quote(final)}")
            _touch(conn, engine, name, name=final)
        elif action == "add_column":
            columns = list(_check_columns(columns + [(column, kind)]))
            conn.exec_driver_sql(f"{target} ADD COLUMN {prep.quote(column)} {TYPES[kind].compile(conn.dialect)}")
        elif action == "rename_column":
            current = table.type_of(column)
            columns = list(_check_columns([(new_name, current) if n == column else (n, t) for n, t in columns]))
            conn.exec_driver_sql(f"{target} RENAME COLUMN {prep.quote(column)} TO {prep.quote(new_name)}")
        elif action == "change_type":
            columns = _change_type(conn, engine, table, target, column, kind)
        elif action == "drop_column":
            table.type_of(column)
            if len(columns) == 1:
                raise TableError("This is the only column. Delete the table instead.")
            columns = [(n, t) for n, t in columns if n != column]
            conn.exec_driver_sql(f"{target} DROP COLUMN {prep.quote(column)}")
        else:
            raise TableError(f"Unknown change {action!r}.")
        if columns != list(table.columns):
            _touch(conn, engine, name, columns=json.dumps(columns))
        changed = _get(conn, engine, final)
    _changed(structure=True)
    return changed


# ---- making them answerable --------------------------------------------------------------
_info: Dict[str, UserTable] = {}  # tables in the current snapshot


def described(name: str) -> Optional[UserTable]:
    return _info.get(name)


def fingerprint() -> str:
    """Changes when any created table's structure does (rows are not part of the schema)."""
    if not enabled():
        return ""
    try:
        parts = [f"{t.name}|{t.description}|{t.columns}" for t in all_tables()]
    except Exception:
        return ""
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _family(type_name: str) -> str:
    low = type_name.lower()
    if any(w in low for w in ("char", "text", "string")):
        return "text"
    if "date" in low or "time" in low:
        return "date"
    return "bool" if "bool" in low else "number"


def join_edges(tables: Iterable[UserTable], snapshot, natural: Dict[str, str]) -> List[Tuple[str, str, str, str]]:
    """How created tables connect: by column name, to dataset keys and to each other.

    A column called like a dataset table's key (``zip_code``) joins that key. The
    semantic layer's ``join_names`` adds everyday names (``borough`` ->
    ``boroughs.borough_name``). Columns with the same name in two created tables join too.
    """
    keys: Dict[str, Tuple[str, str, str]] = {}
    for tname, info in snapshot.tables.items():
        if len(info.primary_keys) == 1:
            pk = info.primary_keys[0]
            kind = next((_family(c.type) for c in info.columns if c.name == pk), "")
            keys.setdefault(pk, (tname, pk, kind))
    for alias, target in natural.items():
        tname, _, column = target.partition(".")
        info = snapshot.tables.get(tname)
        kind = next((_family(c.type) for c in info.columns if c.name == column), "") if info else ""
        if kind:
            keys[alias] = (tname, column, kind)
    edges, seen = [], {}
    for table in tables:
        for column, col_type in table.columns:
            family = {"integer": "number", "decimal": "number", "boolean": "bool"}.get(col_type, col_type)
            hit = keys.get(column)
            if hit and hit[2] == family:
                edges.append((table.name, column, hit[0], hit[1]))
            for other in seen.get((column, family), []):
                edges.append((table.name, column, other, column))
            seen.setdefault((column, family), []).append(table.name)
    return edges


def merge_into(snapshot, layer) -> None:
    """Add the created tables to a schema snapshot; a failure leaves the dataset usable."""
    from .schema_introspection import ColumnInfo, TableInfo, compute_schema_version
    _info.clear()
    if not enabled():
        return
    try:
        engine = get_mutation_engine()
        tables = all_tables(engine)
        if not tables:
            return
        # search_path looks in the dataset schema first, so a name also used there would read the wrong table.
        shadowed = set(sa.inspect(engine).get_table_names(schema=get_settings().ANALYTICS_SCHEMA)) \
            if _schema(engine) else set()
        tables = [t for t in tables if t.name not in snapshot.tables and t.name not in shadowed]
        tables = [replace(t, columns=tuple(c for c in t.columns if c[0] not in chat_hidden_columns(t))) for t in tables]
        edges = join_edges(tables, snapshot, layer.join_names)
        targets = {(a, b): f"{c}.{d}" for a, b, c, d in edges}
        for t in tables:
            columns = [ColumnInfo(ID, "BIGINT", False, is_pk=True)] + [
                ColumnInfo(n, str(TYPES[k].compile(engine.dialect)), True, is_fk=(t.name, n) in targets,
                           fk_target=targets.get((t.name, n))) for n, k in t.columns]
            snapshot.tables[t.name] = TableInfo(t.name, columns, [ID], [], count(t))
            _info[t.name] = t
        snapshot.join_edges = list(snapshot.join_edges) + edges
        snapshot.version = f"{compute_schema_version(snapshot.tables, snapshot.join_edges)}-{layer.digest}"
    except Exception:
        log.exception("created tables could not be added to the schema")


def name_overlap(question: str, table: str) -> float:
    """How strongly a question names a created table: these have no curated synonyms, so
    match on word stems ("budget per borough" -> borough_budgets)."""
    info = _info.get(table)
    if info is None:
        return 0.0

    def stems(text: str) -> set:
        return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())}
    asked = stems(question)
    in_name = stems(table.replace("_", " "))
    in_columns = stems(" ".join(n for n, _ in info.columns).replace("_", " ")) - in_name
    full = 4.0 if in_name and in_name <= asked else 0.0
    return full + 3.0 * len(asked & in_name) + 1.5 * len(asked & in_columns)


def names_created_table(question: str) -> Optional[str]:
    """A created table the question names outright ("borough budgets", "borough_budgets")."""
    def words(text: str) -> List[str]:
        return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())]
    asked = f" {' '.join(words(question.replace('_', ' ')))} "
    hits = [t for t in _info if f" {' '.join(words(t.replace('_', ' ')))} " in asked]
    return max(hits, key=len) if hits else None


def asks_about_created(question: str) -> bool:
    """The question names a created table and one of its columns, so its data can answer it."""
    name = names_created_table(question)
    if name is None:
        return False

    def words(text: str) -> set:
        return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())}
    asked = words(question.replace("_", " ")) - words(name.replace("_", " "))
    hidden = chat_hidden_columns(_info[name])
    if re.search(r"\b(?:rows|records|entries|everything|all)\b", question.lower()):
        return True
    return any(words(n.replace("_", " ")) <= asked for n, _ in _info[name].columns if n not in hidden)


# People name columns freely ("owner_email", "phone_2"), so any of these words hides one.
_PRIVATE_WORDS = {"email", "mail", "phone", "telephone", "password", "passwd", "passport", "ssn", "iban", "birthdate",
                  "birthday", "dob"}


def chat_hidden_columns(table: UserTable) -> List[str]:
    """Columns that look like personal data: chat never sees that they exist."""
    sensitive = get_policy().sensitive_columns

    def private(name: str) -> bool:
        words = {w[:-1] if w.endswith("s") and w != "ssn" else w for w in name.split("_")}
        return name in sensitive or bool(words & _PRIVATE_WORDS) or "date_of_birth" in name
    return [n for n, _ in table.columns if private(n)]

"""Secure, configurable database access.

- Three engines, one per role: the least-privileged *query* engine runs
  generated SQL; the *app* engine stores conversations and audit records; the
  *mutation* engine is used only by the reviewed admin write flow. All three
  default to DATABASE_URL for local development.
- Generated SQL runs in a read-only transaction with statement, lock and
  idle timeouts, a pinned search_path and a work_mem cap. The EXPLAIN cost
  guard runs inside that same transaction, so one connection checkout covers
  both and the plan matches what executes.
- A global semaphore bounds concurrent analytic queries; backend PIDs are
  tracked per request so a disconnected client's query can be cancelled.
"""
import threading
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Set

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import get_settings
from .guardrails.errors import GuardrailError
from .logging_config import log

_engines: Dict[str, Engine] = {}
_engines_lock = threading.Lock()
_query_slots: Optional[threading.BoundedSemaphore] = None
_query_slots_size = 0
# request id -> backend pids of its running queries (candidates run side by side).
_active_backends: Dict[str, Set[int]] = {}
_backends_lock = threading.Lock()


def _create(db_url: str) -> Engine:
    settings = get_settings()
    connect_args: Dict[str, Any] = {}
    kwargs: Dict[str, Any] = {"pool_pre_ping": True, "future": True}
    if db_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
        try:
            import os as _os
            _path = db_url.split("sqlite:///", 1)[-1].split("?")[0]
            if _path and _path != ":memory:":
                _dir = _os.path.dirname(_os.path.abspath(_path))
                if _dir and ("local_db" in _path or _path.endswith(".db")):
                    _os.makedirs(_dir, exist_ok=True)
        except Exception:
            pass
    kwargs.update(pool_size=settings.DB_POOL_SIZE, max_overflow=settings.DB_MAX_OVERFLOW)
    engine = create_engine(db_url, connect_args=connect_args, **kwargs)
    log.info("DB engine created for %s", _redact(db_url))
    return engine


def _engine_for(db_url: str) -> Engine:
    with _engines_lock:
        engine = _engines.get(db_url)
        if engine is None:
            engine = _engines[db_url] = _create(db_url)
        return engine


def get_engine(url: Optional[str] = None) -> Engine:
    """The query engine (least-privileged role) unless a URL is given."""
    return _engine_for(url or get_settings().DATABASE_URL)


def get_app_engine() -> Engine:
    """Engine for conversation memory, audit logs and feedback."""
    settings = get_settings()
    return _engine_for(settings.APP_DATABASE_URL or settings.DATABASE_URL)


def get_mutation_engine() -> Engine:
    """Engine for the admin-approved mutation workflow only."""
    settings = get_settings()
    return _engine_for(settings.MUTATION_DATABASE_URL or settings.DATABASE_URL)


def reset_engine() -> None:
    with _engines_lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()


def _redact(url: str) -> str:
    # Avoid logging passwords.
    if "@" in url and "://" in url:
        try:
            prefix, rest = url.split("://", 1)
            if "@" in rest:
                _, hostpart = rest.rsplit("@", 1)
                return f"{prefix}://***@{hostpart}"
        except Exception:
            pass
    return url


def is_postgres(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


def sql_dialect(engine: Optional[Engine] = None) -> str:
    """SQLGlot dialect name for the query engine."""
    eng = engine or get_engine()
    return "postgres" if is_postgres(eng) else ("sqlite" if eng.dialect.name == "sqlite" else eng.dialect.name)


@contextmanager
def readonly_session(engine: Optional[Engine] = None) -> Iterator[Any]:
    eng = engine or get_engine()
    with eng.connect() as conn:
        with conn.begin():
            if is_postgres(eng):
                settings = get_settings()
                # SET TRANSACTION must be the first command in the transaction.
                conn.execute(text("SET TRANSACTION READ ONLY"))
                conn.execute(text(f"SET LOCAL statement_timeout = {int(settings.QUERY_TIMEOUT_MS)}"))
                conn.execute(text(f"SET LOCAL lock_timeout = {int(settings.LOCK_TIMEOUT_MS)}"))
                conn.execute(text("SET LOCAL idle_in_transaction_session_timeout = "
                                  f"{int(settings.IDLE_IN_TRANSACTION_TIMEOUT_MS)}"))
                # Both values are pattern-validated in Settings.
                conn.execute(text(f"SET LOCAL work_mem = '{settings.WORK_MEM}'"))
                # The dataset first: a created table can never stand in for one of its tables.
                conn.execute(text(f'SET LOCAL search_path = "{settings.ANALYTICS_SCHEMA}", '
                                  f'"{settings.USER_TABLES_SCHEMA}"'))
                # CURRENT_DATE must agree with the server-side resolution of
                # "last month" etc.; the zone name is validated on load.
                from .timeutil import business_timezone, validate_timezone
                tz = validate_timezone(business_timezone()).replace("'", "")
                conn.execute(text(f"SET LOCAL TIME ZONE '{tz}'"))
                # Who is asking, for row-level security policies in the database:
                #   USING (region = current_setting('datagenie.region', true)) or a
                #   lookup keyed by current_setting('datagenie.principal', true).
                from .trace import current_trace
                trace = current_trace()
                conn.execute(text("SELECT set_config('datagenie.principal', :p, true), "
                                  "set_config('datagenie.role', :r, true)"),
                             {"p": getattr(trace, "principal", "local") or "local",
                              "r": getattr(trace, "role", "local") or "local"})
            elif eng.dialect.name == "sqlite":
                conn.execute(text("PRAGMA query_only = ON"))
            try:
                yield conn
            finally:
                # query_only is connection-scoped in SQLite; reset it before
                # returning a pooled connection that persistence may need.
                if eng.dialect.name == "sqlite":
                    conn.execute(text("PRAGMA query_only = OFF"))


def _driver_sql(conn, sql: str) -> str:
    """Escape literal '%' for drivers with %-style placeholders (psycopg2).

    SQLAlchemy passes an (empty) parameter mapping even to exec_driver_sql, so
    psycopg2 would otherwise read LIKE '%a%' as a placeholder.
    """
    if conn.dialect.paramstyle in ("format", "pyformat"):
        return sql.replace("%", "%%")
    return sql


def _plan_summary(plan_json: Any) -> Dict[str, Any]:
    """Total cost, the largest row estimate, and the most expensive scan node."""
    root = plan_json[0]["Plan"]
    max_rows, worst = 0.0, None
    stack = [root]
    while stack:
        node = stack.pop()
        rows = float(node.get("Plan Rows", 0) or 0)
        if rows > max_rows:
            max_rows = rows
        if "Scan" in node.get("Node Type", "") and (worst is None or node.get("Total Cost", 0) > worst.get("Total Cost", 0)):
            worst = node
        stack.extend(node.get("Plans", []) or [])
    worst_text = None
    if worst is not None:
        worst_text = worst.get("Node Type", "Scan") + (f" on {worst['Relation Name']}" if worst.get("Relation Name") else "")
    return {"total_cost": float(root.get("Total Cost", 0) or 0), "max_rows": max_rows, "worst_node": worst_text}


def query_cost_limit(role: Optional[str] = None) -> float:
    """EXPLAIN cost ceiling for a role (MAX_QUERY_COST_BY_ROLE), else MAX_QUERY_COST."""
    settings = get_settings()
    if role is None:
        from .trace import current_trace
        role = getattr(current_trace(), "role", None)
    for item in (getattr(settings, "MAX_QUERY_COST_BY_ROLE", "") or "").split(","):
        name, sep, value = item.strip().partition(":")
        if sep and name.strip().lower() == (role or "").lower():
            try:
                return float(value)
            except ValueError:
                break
    return float(settings.MAX_QUERY_COST)


def _check_plan(conn, sql: str) -> Optional[Dict[str, Any]]:
    settings = get_settings()
    cost_limit = query_cost_limit()
    if cost_limit <= 0 and settings.MAX_PLAN_ROWS <= 0:
        return None
    plan = conn.exec_driver_sql(_driver_sql(conn, "EXPLAIN (FORMAT JSON) " + sql)).scalar()
    if isinstance(plan, str):
        import json
        plan = json.loads(plan)
    try:
        summary = _plan_summary(plan)
    except (TypeError, KeyError, IndexError, ValueError):
        return None
    hint = f" Most expensive step: {summary['worst_node']}." if summary["worst_node"] else ""
    if cost_limit > 0 and summary["total_cost"] > cost_limit:
        raise GuardrailError("cost_exceeded", f"Query planner cost {summary['total_cost']:.0f} exceeds the "
                                              f"limit {cost_limit:.0f}.{hint} Add a filter or pre-aggregate.")
    if settings.MAX_PLAN_ROWS > 0 and summary["max_rows"] > settings.MAX_PLAN_ROWS:
        raise GuardrailError("cost_exceeded", f"Query would process about {summary['max_rows']:.0f} rows, above the "
                                              f"limit {settings.MAX_PLAN_ROWS:.0f}.{hint} Add a filter or pre-aggregate.")
    return summary


def query_cost(sql: str, engine: Optional[Engine] = None) -> Optional[float]:
    """Return PostgreSQL planner total cost, or None for other dialects."""
    eng = engine or get_engine()
    if not is_postgres(eng):
        return None
    with readonly_session(eng) as conn:
        plan = conn.exec_driver_sql(_driver_sql(conn, "EXPLAIN (FORMAT JSON) " + sql)).scalar()
    try:
        return float(plan[0]["Plan"]["Total Cost"])
    except (TypeError, KeyError, IndexError, ValueError):
        return None


def _slots() -> threading.BoundedSemaphore:
    global _query_slots, _query_slots_size
    size = max(1, int(get_settings().DB_MAX_CONCURRENT_QUERIES))
    if _query_slots is None or _query_slots_size != size:
        _query_slots, _query_slots_size = threading.BoundedSemaphore(size), size
    return _query_slots


def cancel_query(request_id: str) -> bool:
    """Cancel the in-flight analytic queries for a request (PostgreSQL only)."""
    with _backends_lock:
        pids = sorted(_active_backends.get(request_id) or ())
    if not pids:
        return False
    try:
        with get_engine().connect() as conn:
            for pid in pids:
                conn.execute(text("SELECT pg_cancel_backend(:pid)"), {"pid": pid})
        log.info("cancelled backends %s for request %s", pids, request_id)
        return True
    except Exception as exc:
        log.warning("query cancellation failed for %s: %s", request_id, exc)
        return False


def execute_readonly_sql(
    sql: str,
    params: Optional[Dict[str, Any]] = None,
    engine: Optional[Engine] = None,
    max_rows: Optional[int] = None,
    request_id: Optional[str] = None,
    check_plan: bool = False,
    wait_for_slot: bool = True,
) -> Dict[str, Any]:
    """Execute a validated SELECT and return columns + rows (list of dicts).

    ``wait_for_slot=False`` (an optional cross-check query) takes a query slot
    only when one is free now, so it never makes another request wait.
    """
    settings = get_settings()
    limit = max_rows or settings.MAX_ROWS
    eng = engine or get_engine()
    slots = _slots()
    acquired = (slots.acquire(timeout=max(1.0, settings.QUERY_TIMEOUT_MS / 1000)) if wait_for_slot
                else slots.acquire(blocking=False))
    if not acquired:
        raise GuardrailError("db_busy", "All analytic query slots are busy.")
    pid = None
    try:
        with readonly_session(eng) as conn:
            plan = None
            if is_postgres(eng):
                if request_id:
                    pid = conn.execute(text("SELECT pg_backend_pid()")).scalar()
                    with _backends_lock:
                        _active_backends.setdefault(request_id, set()).add(pid)
                if check_plan:
                    plan = _check_plan(conn, sql)
            # exec_driver_sql avoids SQLAlchemy treating ":word" in literals as
            # bind parameters; parameterized internal lookups still use text().
            result = conn.execute(text(sql), params) if params else conn.exec_driver_sql(_driver_sql(conn, sql))
            cols: List[str] = list(result.keys())
            raw = result.fetchmany(limit + 1)
            truncated = len(raw) > limit
            rows: List[Dict[str, Any]] = []
            for r in raw[:limit]:
                try:
                    rows.append(dict(r._mapping))
                except Exception:
                    rows.append({c: v for c, v in zip(cols, r)})
            safe_rows = [_json_safe_row(r) for r in _plain_days(rows)]
            out = {"columns": cols, "rows": safe_rows, "row_count": len(safe_rows), "truncated": truncated}
            if plan:
                out["plan"] = plan
            return out
    finally:
        if request_id and pid is not None:
            with _backends_lock:
                running = _active_backends.get(request_id)
                if running is not None:
                    running.discard(pid)
                    if not running:
                        _active_backends.pop(request_id, None)
        slots.release()


def _plain_days(rows: list) -> list:
    """A time column that is always midnight holds days ("2026-01-05T00:00:00-05:00", from DATE_TRUNC): show the day."""
    import datetime
    for column in rows[0] if rows else ():
        values = [r[column] for r in rows if r[column] is not None]
        if values and all(isinstance(v, datetime.datetime) and v.time() == datetime.time() for v in values):
            for r in rows:
                r[column] = r[column].date() if r[column] is not None else None
    return rows


def _json_safe_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in row.items():
        if v is None or isinstance(v, (str, int, float, bool)):
            out[k] = v
        else:
            # dates, Decimals, UUIDs -> str
            try:
                import datetime, decimal
                if isinstance(v, (datetime.date, datetime.datetime, datetime.time)):
                    out[k] = v.isoformat()
                elif isinstance(v, decimal.Decimal):
                    out[k] = float(v)
                else:
                    out[k] = str(v)
            except Exception:
                out[k] = str(v)
    return out

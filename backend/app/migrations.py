"""Versioned migrations for Data Genie's own tables (datagenie_*).

Request code never runs DDL. ``python -m scripts.migrate`` applies pending
migrations with a role that owns the tables; the API's app role only needs
SELECT/INSERT/UPDATE/DELETE. Development and tests may set AUTO_MIGRATE (the
default outside production) so the API applies them on first use.

Each migration is idempotent, so a database created by the old in-request DDL
or by the old 03_memory.sql is brought to the current version without changes
to existing rows. Applied versions are recorded in datagenie_schema_migrations.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, List

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

from .logging_config import log

TABLE = "datagenie_schema_migrations"


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[Connection], None]


def _add_missing_columns(conn: Connection, table: str, columns) -> None:
    existing = {c["name"] for c in inspect(conn).get_columns(table)}
    for name, ddl_type in columns:
        if name not in existing:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))


def _m1_memory(conn: Connection) -> None:
    for statement in (
        """CREATE TABLE IF NOT EXISTS datagenie_sessions (
            conversation_id VARCHAR(80) PRIMARY KEY,
            owner_id VARCHAR(80) NOT NULL DEFAULT 'local',
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL,
            pending_clarification TEXT NOT NULL DEFAULT '{}'
        )""",
        """CREATE TABLE IF NOT EXISTS datagenie_messages (
            message_id VARCHAR(40) PRIMARY KEY,
            conversation_id VARCHAR(80) NOT NULL REFERENCES datagenie_sessions(conversation_id) ON DELETE CASCADE,
            role VARCHAR(20) NOT NULL, content TEXT NOT NULL, metadata TEXT, created_at TIMESTAMP NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS datagenie_request_logs (
            log_id VARCHAR(40) PRIMARY KEY, conversation_id VARCHAR(80), request_text TEXT NOT NULL,
            classification VARCHAR(40), sql_text TEXT, selected_tables TEXT, row_count INTEGER,
            latency_ms INTEGER, status VARCHAR(20) NOT NULL, error_text TEXT, created_at TIMESTAMP NOT NULL,
            error_code VARCHAR(40), timings TEXT, llm_calls INTEGER, llm_tokens INTEGER,
            cache_hit INTEGER, repair_count INTEGER, guardrail_codes TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS datagenie_feedback (
            feedback_id VARCHAR(40) PRIMARY KEY,
            message_id VARCHAR(40) NOT NULL UNIQUE REFERENCES datagenie_messages(message_id) ON DELETE CASCADE,
            rating VARCHAR(10) NOT NULL,
            comment TEXT,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_datagenie_messages_session ON datagenie_messages(conversation_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_datagenie_logs_created ON datagenie_request_logs(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_datagenie_feedback_message ON datagenie_feedback(message_id)",
    ):
        conn.execute(text(statement))
    # Columns added after the first release (databases created by older code).
    _add_missing_columns(conn, "datagenie_sessions", [("owner_id", "VARCHAR(80) NOT NULL DEFAULT 'local'")])
    _add_missing_columns(conn, "datagenie_messages", [("metadata", "TEXT")])
    _add_missing_columns(conn, "datagenie_request_logs", [
        ("error_code", "VARCHAR(40)"), ("timings", "TEXT"), ("llm_calls", "INTEGER"),
        ("llm_tokens", "INTEGER"), ("cache_hit", "INTEGER"), ("repair_count", "INTEGER"),
        ("guardrail_codes", "TEXT")])


def _m2_admin_audit(conn: Connection) -> None:
    """Who looked at audit data: admin access gets its own trail (Phase 3.5)."""
    conn.execute(text("""CREATE TABLE IF NOT EXISTS datagenie_admin_audit (
        audit_id VARCHAR(40) PRIMARY KEY,
        principal VARCHAR(120) NOT NULL,
        role VARCHAR(20) NOT NULL,
        action VARCHAR(120) NOT NULL,
        detail TEXT,
        created_at TIMESTAMP NOT NULL
    )"""))
    conn.execute(text("CREATE INDEX IF NOT EXISTS idx_datagenie_admin_audit_created ON datagenie_admin_audit(created_at)"))


def _m3_request_log_principal_model(conn: Connection) -> None:
    """Per-principal metrics and model comparison need these on each request."""
    _add_missing_columns(conn, "datagenie_request_logs", [("principal", "VARCHAR(120)"), ("model", "VARCHAR(120)")])


def _m4_session_title(conn: Connection) -> None:
    """Conversations can be renamed in the chat sidebar."""
    _add_missing_columns(conn, "datagenie_sessions", [("title", "VARCHAR(200)")])


MIGRATIONS: List[Migration] = [
    Migration(1, "memory and request-log tables", _m1_memory),
    Migration(2, "admin audit trail", _m2_admin_audit),
    Migration(3, "request log principal and model", _m3_request_log_principal_model),
    Migration(4, "conversation titles", _m4_session_title),
]
LATEST = MIGRATIONS[-1].version


def _ensure_version_table(conn: Connection) -> None:
    conn.execute(text(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
        version INTEGER PRIMARY KEY, name VARCHAR(200) NOT NULL, applied_at TIMESTAMP NOT NULL)"""))


def current_version(engine: Engine) -> int:
    """Highest applied version; 0 when the version table does not exist."""
    if not inspect(engine).has_table(TABLE):
        return 0
    with engine.connect() as conn:
        return int(conn.execute(text(f"SELECT COALESCE(MAX(version), 0) FROM {TABLE}")).scalar() or 0)


def pending(engine: Engine) -> List[Migration]:
    done = current_version(engine)
    return [m for m in MIGRATIONS if m.version > done]


def migrate(engine: Engine, grant_to: str = "datagenie_app") -> List[int]:
    """Apply pending migrations, each in its own transaction. Returns applied versions."""
    applied: List[int] = []
    with engine.begin() as conn:
        _ensure_version_table(conn)
    for m in pending(engine):
        with engine.begin() as conn:
            m.apply(conn)
            conn.execute(text(f"INSERT INTO {TABLE} (version, name, applied_at) VALUES (:v, :n, :t)"),
                         {"v": m.version, "n": m.name, "t": datetime.now(timezone.utc).isoformat()})
        applied.append(m.version)
        log.info("migration %d applied: %s", m.version, m.name)
    if engine.dialect.name == "postgresql" and grant_to:
        _grant_app_role(engine, grant_to)
    return applied


def _grant_app_role(engine: Engine, role: str) -> None:
    """The app role gets DML on datagenie_* tables, never DDL; skipped if the role does not exist."""
    with engine.begin() as conn:
        if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first():
            return
        tables = conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() AND tablename LIKE 'datagenie\\_%'"
        )).scalars().all()
        for table in tables:
            if table == TABLE:
                conn.execute(text(f'GRANT SELECT ON "{table}" TO "{role}"'))
            else:
                conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{table}" TO "{role}"'))

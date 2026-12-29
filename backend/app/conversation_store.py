"""Database-backed conversation memory and dashboard audit log.

Operational tables use the ``datagenie_`` prefix, rather than ``dg_``. They
live in the same database but are excluded from Text-to-SQL retrieval.
"""
from datetime import datetime, timezone
import json
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from .db import get_app_engine as get_engine

_ready_engines: set = set()

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MigrationsPending(RuntimeError):
    """The database is behind the code; run ``python -m scripts.migrate``."""


def ensure_tables() -> None:
    """Make sure Data Genie's tables are at the current migration version.

    With AUTO_MIGRATE (default outside production) pending migrations are
    applied here, for local development and tests. Otherwise request code never
    runs DDL: a database behind the code raises MigrationsPending, which
    readiness reports, and ``python -m scripts.migrate`` fixes.
    """
    from .config import get_settings
    from . import migrations
    engine = get_engine()
    key = str(engine.url)
    if key in _ready_engines:
        return
    settings = get_settings()
    auto = settings.AUTO_MIGRATE if settings.AUTO_MIGRATE is not None else settings.APP_ENV != "production"
    if auto:
        migrations.migrate(engine)
    else:
        behind = migrations.pending(engine)
        if behind:
            raise MigrationsPending(
                f"database is at migration {migrations.current_version(engine)}, code needs "
                f"{migrations.LATEST}; run python -m scripts.migrate")
    _ready_engines.add(key)


def get_or_create(cid: Optional[str], owner_id: str = "local", allow_admin: bool = False) -> str:
    ensure_tables()
    nid = cid or f"conv-{uuid.uuid4().hex[:12]}"
    with get_engine().begin() as conn:
        found = conn.execute(text("SELECT owner_id FROM datagenie_sessions WHERE conversation_id = :cid"), {"cid": nid}).first()
        if found and found[0] != owner_id and not allow_admin:
            raise PermissionError("This conversation belongs to another principal.")
        if not found:
            now = _now()
            conn.execute(text("""INSERT INTO datagenie_sessions
                (conversation_id, owner_id, created_at, updated_at, pending_clarification)
                VALUES (:cid, :owner, :created, :updated, :pending)"""),
                {"cid": nid, "owner": owner_id, "created": now, "updated": now, "pending": "{}"})
    return nid


def append(cid: str, role: str, content: str, metadata: Optional[Dict[str, Any]] = None,
           owner_id: str = "local", allow_admin: bool = False) -> str:
    get_or_create(cid, owner_id, allow_admin)
    now = _now()
    message_id = uuid.uuid4().hex
    with get_engine().begin() as conn:
        conn.execute(text("""INSERT INTO datagenie_messages
            (message_id, conversation_id, role, content, metadata, created_at)
            VALUES (:id, :cid, :role, :content, :metadata, :created)"""),
            {"id": message_id, "cid": cid, "role": role, "content": content,
             "metadata": json.dumps(metadata) if metadata else None, "created": now})
        conn.execute(text("UPDATE datagenie_sessions SET updated_at = :updated WHERE conversation_id = :cid"),
                     {"updated": now, "cid": cid})
    return message_id


def history(cid: str, limit: int = 50, owner_id: str = "local", allow_admin: bool = False) -> List[Dict[str, Any]]:
    get_or_create(cid, owner_id, allow_admin)
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT message_id, role, content, metadata FROM datagenie_messages
            WHERE conversation_id = :cid ORDER BY created_at DESC LIMIT :limit"""),
            {"cid": cid, "limit": limit}).mappings().all()
    messages = []
    for row in reversed(rows):
        try:
            metadata = json.loads(row["metadata"]) if row["metadata"] else None
        except (TypeError, json.JSONDecodeError):
            metadata = None
        messages.append({"message_id": row["message_id"], "role": row["role"], "content": row["content"], "metadata": metadata})
    return messages


def get_message(message_id: str, owner_id: str = "local", allow_admin: bool = False) -> Dict[str, Any]:
    """One assistant message with its metadata; only its owner (or an admin) may see it."""
    ensure_tables()
    with get_engine().connect() as conn:
        row = conn.execute(text("""SELECT s.owner_id, m.conversation_id, m.metadata FROM datagenie_messages m
            JOIN datagenie_sessions s ON s.conversation_id = m.conversation_id
            WHERE m.message_id = :id AND m.role = 'assistant'"""), {"id": message_id}).mappings().first()
    if not row:
        raise LookupError("Message not found.")
    if row["owner_id"] != owner_id and not allow_admin:
        raise PermissionError("This message belongs to another principal.")
    return {"conversation_id": row["conversation_id"], "raw": row["metadata"],
            "metadata": json.loads(row["metadata"]) if row["metadata"] else {}}


def replace_metadata(message_id: str, raw: Optional[str], metadata: Dict[str, Any]) -> bool:
    """Store new metadata only if it still equals ``raw``; False when someone else changed it first."""
    with get_engine().begin() as conn:
        done = conn.execute(text("""UPDATE datagenie_messages SET metadata = :new
            WHERE message_id = :id AND metadata = :old"""),
            {"new": json.dumps(metadata), "id": message_id, "old": raw})
    return bool(done.rowcount)


def set_pending(
    cid: str,
    questions: List[str],
    original_question: str = "",
    query_spec: Optional[Dict] = None,
    clarification_context: str = "",
    owner_id: str = "local",
    allow_admin: bool = False,
) -> None:
    get_or_create(cid, owner_id, allow_admin)
    pending = {
        "questions": questions,
        "original_question": original_question,
        "query_spec": query_spec or {},
        "clarification_context": clarification_context,
    }
    with get_engine().begin() as conn:
        conn.execute(text("""UPDATE datagenie_sessions
            SET pending_clarification = :pending, updated_at = :updated WHERE conversation_id = :cid"""),
            {"pending": json.dumps(pending), "updated": _now(), "cid": cid})


def pop_pending(cid: str, owner_id: str = "local", allow_admin: bool = False) -> Dict[str, Any]:
    get_or_create(cid, owner_id, allow_admin)
    empty: Dict[str, Any] = {"questions": [], "original_question": "", "query_spec": {}, "clarification_context": ""}
    with get_engine().begin() as conn:
        raw = conn.execute(text("SELECT pending_clarification FROM datagenie_sessions WHERE conversation_id = :cid"),
                           {"cid": cid}).scalar()
        conn.execute(text("UPDATE datagenie_sessions SET pending_clarification = :pending, updated_at = :updated WHERE conversation_id = :cid"),
                     {"pending": "{}", "updated": _now(), "cid": cid})
    try:
        return {**empty, **json.loads(raw or "{}")}
    except (TypeError, json.JSONDecodeError):
        return empty


def log_request(conversation_id: str, request_text: str, result: Optional[Dict[str, Any]], latency_ms: int,
                error: Optional[str] = None, principal: Optional[str] = None) -> None:
    ensure_tables()
    result = result or {}
    trace = result.get("trace") or {}
    with get_engine().begin() as conn:
        conn.execute(text("""INSERT INTO datagenie_request_logs
            (log_id, conversation_id, request_text, classification, sql_text, selected_tables,
             row_count, latency_ms, status, error_text, created_at, error_code, timings, llm_calls,
             llm_tokens, cache_hit, repair_count, guardrail_codes, principal, model)
            VALUES (:id, :cid, :request, :classification, :sql, :tables, :rows, :latency, :status, :error,
                    :created, :error_code, :timings, :llm_calls, :llm_tokens, :cache_hit, :repairs, :codes,
                    :principal, :model)"""),
            {"id": uuid.uuid4().hex, "cid": conversation_id, "request": request_text,
             "classification": result.get("classification"), "sql": result.get("sql"),
             "tables": json.dumps(result.get("selected_tables") or []), "rows": result.get("row_count", 0),
             "latency": latency_ms, "status": "error" if error else "ok",
             # Internal detail for operators; never returned to chat clients.
             "error": error or result.get("validation_error"), "created": _now(),
             "error_code": result.get("error_code"),
             "timings": json.dumps(trace.get("timings") or {}),
             "llm_calls": int(trace.get("llm_calls") or 0), "llm_tokens": int(trace.get("llm_tokens") or 0),
             "cache_hit": 1 if trace.get("cache_hit") else 0, "repairs": int(result.get("repair_count") or 0),
             "codes": json.dumps(trace.get("guardrail_codes") or []),
             "principal": principal or trace.get("principal"), "model": result.get("model")})


def record_admin_access(principal: str, role: str, action: str, detail: str = "") -> None:
    """Audit trail for access to audit data and admin controls (who looked at what)."""
    ensure_tables()
    with get_engine().begin() as conn:
        conn.execute(text("""INSERT INTO datagenie_admin_audit (audit_id, principal, role, action, detail, created_at)
            VALUES (:id, :p, :r, :a, :d, :t)"""),
            {"id": uuid.uuid4().hex, "p": principal, "r": role, "a": action[:120], "d": (detail or "")[:2000],
             "t": _now()})


def admin_audit(limit: int = 200) -> List[Dict[str, Any]]:
    ensure_tables()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT principal, role, action, detail, created_at FROM datagenie_admin_audit
            ORDER BY created_at DESC LIMIT :n"""), {"n": limit}).mappings().all()
    return [dict(r) for r in rows]


def record_feedback(message_id: str, rating: str, comment: Optional[str], owner_id: str = "local",
                    allow_admin: bool = False) -> None:
    """Upsert one owner-scoped quality signal for an assistant response."""
    ensure_tables()
    if rating not in {"up", "down"}:
        raise ValueError("rating must be 'up' or 'down'")
    with get_engine().begin() as conn:
        message = conn.execute(text("""SELECT s.owner_id, m.role FROM datagenie_messages m
            JOIN datagenie_sessions s ON s.conversation_id = m.conversation_id
            WHERE m.message_id = :message_id"""), {"message_id": message_id}).mappings().first()
        if not message or message["role"] != "assistant":
            raise ValueError("Assistant response not found.")
        if message["owner_id"] != owner_id and not allow_admin:
            raise PermissionError("This response belongs to another principal.")
        now = _now()
        conn.execute(text("""INSERT INTO datagenie_feedback
            (feedback_id, message_id, rating, comment, created_at, updated_at)
            VALUES (:id, :message_id, :rating, :comment, :created, :updated)
            ON CONFLICT(message_id) DO UPDATE SET rating = excluded.rating,
              comment = excluded.comment, updated_at = excluded.updated_at"""),
            {"id": uuid.uuid4().hex, "message_id": message_id, "rating": rating,
             "comment": comment or None, "created": now, "updated": now})


def _owned(conn, cid: str, owner_id: str, allow_admin: bool) -> None:
    found = conn.execute(text("SELECT owner_id FROM datagenie_sessions WHERE conversation_id = :cid"),
                         {"cid": cid}).first()
    if not found:
        raise LookupError("Conversation not found.")
    if found[0] != owner_id and not allow_admin:
        raise PermissionError("This conversation belongs to another principal.")


def list_conversations(owner_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    """The principal's own conversations, newest first, titled by their rename or first question."""
    ensure_tables()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT s.conversation_id, s.title, s.created_at, s.updated_at,
                (SELECT m.content FROM datagenie_messages m WHERE m.conversation_id = s.conversation_id
                   AND m.role = 'user' ORDER BY m.created_at ASC LIMIT 1) AS first_question,
                (SELECT COUNT(*) FROM datagenie_messages m2 WHERE m2.conversation_id = s.conversation_id) AS message_count
            FROM datagenie_sessions s WHERE s.owner_id = :owner
            ORDER BY s.updated_at DESC LIMIT :limit"""), {"owner": owner_id, "limit": limit}).mappings().all()
    out = []
    for row in rows:
        if not row["message_count"]:
            continue
        title = (row["title"] or row["first_question"] or "New chat").strip()
        out.append({"conversation_id": row["conversation_id"], "title": title[:120],
                    "created_at": _iso(row["created_at"]), "updated_at": _iso(row["updated_at"]),
                    "message_count": int(row["message_count"])})
    return out


def rename_conversation(cid: str, title: str, owner_id: str, allow_admin: bool = False) -> None:
    ensure_tables()
    with get_engine().begin() as conn:
        _owned(conn, cid, owner_id, allow_admin)
        conn.execute(text("UPDATE datagenie_sessions SET title = :title WHERE conversation_id = :cid"),
                     {"title": title.strip()[:200] or None, "cid": cid})


def delete_conversation(cid: str, owner_id: str, allow_admin: bool = False) -> None:
    """Delete a conversation, its messages and their feedback. Request audit records are kept."""
    ensure_tables()
    with get_engine().begin() as conn:
        _owned(conn, cid, owner_id, allow_admin)
        conn.execute(text("""DELETE FROM datagenie_feedback WHERE message_id IN
            (SELECT message_id FROM datagenie_messages WHERE conversation_id = :cid)"""), {"cid": cid})
        conn.execute(text("DELETE FROM datagenie_messages WHERE conversation_id = :cid"), {"cid": cid})
        conn.execute(text("DELETE FROM datagenie_sessions WHERE conversation_id = :cid"), {"cid": cid})


def _iso(value: Any) -> str:
    if value is None:
        return ""
    return value.isoformat() if hasattr(value, "isoformat") else str(value).replace(" ", "T", 1)


def dashboard_analytics(limit: int = 5000, bucket: str = "day") -> Dict[str, Any]:
    """Time series and per-model comparison over the most recent audit records.

    Aggregated in Python (like summarize_request_logs) so SQLite and Postgres
    agree. Only metadata is used: no question text or SQL leaves this function.
    """
    ensure_tables()
    with get_engine().connect() as conn:
        logs = [dict(r) for r in conn.execute(text("""SELECT created_at, latency_ms, status, error_code, model,
            llm_calls, selected_tables FROM datagenie_request_logs ORDER BY created_at DESC LIMIT :limit"""),
            {"limit": limit}).mappings().all()]
        feedback = conn.execute(text("""SELECT f.rating, m.metadata FROM datagenie_feedback f
            JOIN datagenie_messages m ON m.message_id = f.message_id""")).mappings().all()
    width = 13 if bucket == "hour" else 10
    series: Dict[str, Dict[str, Any]] = {}
    models: Dict[str, Dict[str, Any]] = {}
    tables: Dict[str, int] = {}
    for item in logs:
        key = _iso(item.get("created_at"))[:width]
        if not key:
            continue
        label = key + (":00" if bucket == "hour" else "")
        failed = item.get("status") != "ok"
        blocked = bool(item.get("error_code"))
        point = series.setdefault(label, {"bucket": label, "requests": 0, "failures": 0, "blocked": 0, "_lat": []})
        point["requests"] += 1
        point["failures"] += failed
        point["blocked"] += blocked
        model = item.get("model") or "no model call"
        entry = models.setdefault(model, {"model": model, "requests": 0, "failures": 0, "blocked": 0, "_lat": [],
                                          "_calls": [], "feedback_up": 0, "feedback_down": 0})
        entry["requests"] += 1
        entry["failures"] += failed
        entry["blocked"] += blocked
        if item.get("latency_ms") is not None:
            point["_lat"].append(int(item["latency_ms"]))
            entry["_lat"].append(int(item["latency_ms"]))
        if item.get("llm_calls") is not None:
            entry["_calls"].append(int(item["llm_calls"]))
        for table in _json_field(item.get("selected_tables"), []):
            tables[table] = tables.get(table, 0) + 1
    for row in feedback:
        meta = _json_field(row["metadata"], {})
        model = (meta.get("model") if isinstance(meta, dict) else None) or "no model call"
        entry = models.get(model)
        if entry is not None:
            entry["feedback_up" if row["rating"] == "up" else "feedback_down"] += 1

    def finish(entry: Dict[str, Any]) -> Dict[str, Any]:
        lat = entry.pop("_lat")
        calls = entry.pop("_calls", None)
        entry["p50_latency_ms"] = _percentile(lat, 50)
        entry["p95_latency_ms"] = _percentile(lat, 95)
        if calls is not None:
            entry["avg_llm_calls"] = round(sum(calls) / len(calls), 2) if calls else None
        if "feedback_up" in entry:
            total = entry["feedback_up"] + entry["feedback_down"]
            entry["feedback_score"] = round(entry["feedback_up"] / total, 4) if total else None
        entry["failure_rate"] = round(entry["failures"] / entry["requests"], 4) if entry["requests"] else 0.0
        return entry

    return {
        "bucket": "hour" if bucket == "hour" else "day",
        "window_requests": len(logs),
        "timeseries": [finish(series[k]) for k in sorted(series)],
        "by_model": sorted((finish(m) for m in models.values()), key=lambda m: -m["requests"]),
        "top_tables": [{"table": t, "count": c} for t, c in sorted(tables.items(), key=lambda kv: -kv[1])[:10]],
    }


def dashboard_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    ensure_tables()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT s.conversation_id, s.created_at, s.updated_at, COUNT(m.message_id) AS message_count
            FROM datagenie_sessions s LEFT JOIN datagenie_messages m ON m.conversation_id = s.conversation_id
            GROUP BY s.conversation_id, s.created_at, s.updated_at ORDER BY s.updated_at DESC LIMIT :limit"""),
            {"limit": limit}).mappings().all()
    return [dict(r) for r in rows]


def dashboard_logs(limit: int = 100) -> List[Dict[str, Any]]:
    ensure_tables()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT log_id, conversation_id, request_text, classification, row_count,
            latency_ms, status, error_text, created_at FROM datagenie_request_logs
            ORDER BY created_at DESC LIMIT :limit"""), {"limit": limit}).mappings().all()
    return [dict(r) for r in rows]


def _percentile(values: List[float], pct: int) -> Optional[float]:
    """Nearest-rank percentile; intuitive for small windows as well."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, (pct * len(ordered) + 99) // 100 - 1)]


def _json_field(raw: Any, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, json.JSONDecodeError):
        return default


def summarize_request_logs(logs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Return portable, privacy-safe operational aggregates for the dashboard.

    Aggregation deliberately happens in Python rather than using database-specific
    percentile functions, so local SQLite and production Postgres report the same
    values.  Only audit metadata is used; request text and generated SQL are not
    exposed in this summary.
    """
    total = len(logs)
    successful = sum(1 for item in logs if item.get("status") == "ok")
    failed = total - successful
    latency = [int(item["latency_ms"]) for item in logs if item.get("latency_ms") is not None]
    classifications: Dict[str, int] = {}
    for item in logs:
        label = item.get("classification") or "unknown"
        classifications[label] = classifications.get(label, 0) + 1

    # Guardrail and efficiency signals.
    blocked: Dict[str, int] = {}
    triggered: Dict[str, int] = {}
    node_times: Dict[str, List[float]] = {}
    llm_calls: List[int] = []
    cache_hits = 0
    repaired = repaired_ok = 0
    for item in logs:
        code = item.get("error_code")
        if code:
            blocked[code] = blocked.get(code, 0) + 1
        for event in _json_field(item.get("guardrail_codes"), []):
            triggered[event] = triggered.get(event, 0) + 1
        for node, ms in _json_field(item.get("timings"), {}).items():
            node_times.setdefault(node, []).append(float(ms))
        if item.get("llm_calls") is not None:
            llm_calls.append(int(item["llm_calls"]))
        cache_hits += 1 if item.get("cache_hit") else 0
        if item.get("repair_count"):
            repaired += 1
            repaired_ok += 0 if code else 1
    return {
        "window_requests": total,
        "successful_requests": successful,
        "failed_requests": failed,
        "failure_rate": round(failed / total, 4) if total else 0.0,
        "avg_latency_ms": round(sum(latency) / len(latency), 1) if latency else None,
        "p50_latency_ms": _percentile(latency, 50),
        "p95_latency_ms": _percentile(latency, 95),
        "classification_counts": dict(sorted(classifications.items())),
        "blocked_by_code": dict(sorted(blocked.items())),
        "block_rate": round(sum(blocked.values()) / total, 4) if total else 0.0,
        "guardrail_events": dict(sorted(triggered.items())),
        "repair_success_rate": round(repaired_ok / repaired, 4) if repaired else None,
        "cache_hit_rate": round(cache_hits / total, 4) if total else 0.0,
        "avg_llm_calls": round(sum(llm_calls) / len(llm_calls), 2) if llm_calls else None,
        "node_latency_ms": {node: {"p50": _percentile(v, 50), "p95": _percentile(v, 95)}
                            for node, v in sorted(node_times.items())},
    }


def dashboard_metrics(limit: int = 1000) -> Dict[str, Any]:
    """Summarize the most recent audit records for operational monitoring."""
    ensure_tables()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT classification, latency_ms, status, error_code, timings,
            llm_calls, cache_hit, repair_count, guardrail_codes
            FROM datagenie_request_logs ORDER BY created_at DESC LIMIT :limit"""),
            {"limit": limit}).mappings().all()
    metrics = summarize_request_logs([dict(row) for row in rows])
    metrics["window_size"] = limit
    with get_engine().connect() as conn:
        feedback = conn.execute(text("SELECT rating, COUNT(*) AS count FROM datagenie_feedback GROUP BY rating")).mappings().all()
    feedback_counts = {str(row["rating"]): int(row["count"]) for row in feedback}
    metrics["positive_feedback"] = feedback_counts.get("up", 0)
    metrics["negative_feedback"] = feedback_counts.get("down", 0)
    total_feedback = metrics["positive_feedback"] + metrics["negative_feedback"]
    metrics["feedback_score"] = round(metrics["positive_feedback"] / total_feedback, 4) if total_feedback else None
    return metrics


def _question_before(conn, cid: str, created: Any) -> Optional[str]:
    return conn.execute(text("""SELECT content FROM datagenie_messages
        WHERE conversation_id = :cid AND role = 'user' AND created_at <= :created
        ORDER BY created_at DESC LIMIT 1"""), {"cid": cid, "created": created}).scalar()


def _case(row, question: Optional[str], metadata: Dict[str, Any]) -> Dict[str, Any]:
    consensus = metadata.get("consensus") or {}
    return {"message_id": row["message_id"], "question": question, "comment": row.get("comment"),
            "classification": metadata.get("classification"), "sql": metadata.get("sql"),
            "row_count": metadata.get("row_count"), "answer_source": metadata.get("answer_source"),
            "assumptions": metadata.get("assumptions") or [],
            "alternative_sql": (consensus.get("alternative") or {}).get("sql")}


def feedback_cases(rating: str = "down", limit: int = 200) -> List[Dict[str, Any]]:
    """Rated answers ("down" or "up") with the user question that produced them. Read-only."""
    ensure_tables()
    with get_engine().connect() as conn:
        rows = conn.execute(text("""SELECT f.message_id, f.comment, f.updated_at, m.conversation_id,
                m.metadata, m.created_at
            FROM datagenie_feedback f JOIN datagenie_messages m ON m.message_id = f.message_id
            WHERE f.rating = :rating ORDER BY f.updated_at DESC LIMIT :limit"""),
                            {"rating": rating, "limit": limit}).mappings().all()
        return [_case(row, _question_before(conn, row["conversation_id"], row["created_at"]),
                      _json_field(row["metadata"], {}) or {}) for row in rows]


def negative_feedback_cases(limit: int = 200) -> List[Dict[str, Any]]:
    """Thumbs-down answers with the user question that produced them."""
    return feedback_cases("down", limit)


def answered_message(message_id: str) -> Optional[Dict[str, Any]]:
    """One assistant answer with its question (for confirming it as a verified example). Read-only."""
    ensure_tables()
    with get_engine().connect() as conn:
        row = conn.execute(text("""SELECT message_id, conversation_id, metadata, created_at FROM datagenie_messages
            WHERE message_id = :id AND role = 'assistant'"""), {"id": message_id}).mappings().first()
        if row is None:
            return None
        return _case(row, _question_before(conn, row["conversation_id"], row["created_at"]),
                     _json_field(row["metadata"], {}) or {})


def clear_all() -> None:
    ensure_tables()
    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM datagenie_feedback"))
        conn.execute(text("DELETE FROM datagenie_request_logs"))
        conn.execute(text("DELETE FROM datagenie_messages"))
        conn.execute(text("DELETE FROM datagenie_sessions"))


def purge_older_than(days: int) -> Dict[str, int]:
    """Delete conversations idle for ``days`` and request logs older than ``days``.

    Run on a schedule (``python -m scripts.purge_old_records``) to enforce the
    retention period agreed for user questions, SQL and results.
    """
    from datetime import timedelta
    if days <= 0:
        raise ValueError("days must be positive")
    ensure_tables()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    stale = "SELECT conversation_id FROM datagenie_sessions WHERE updated_at < :cutoff"
    counts: Dict[str, int] = {}
    with get_engine().begin() as conn:
        counts["feedback"] = conn.execute(text(
            f"DELETE FROM datagenie_feedback WHERE message_id IN (SELECT message_id FROM datagenie_messages "
            f"WHERE conversation_id IN ({stale}))"), {"cutoff": cutoff}).rowcount
        counts["messages"] = conn.execute(text(
            f"DELETE FROM datagenie_messages WHERE conversation_id IN ({stale})"), {"cutoff": cutoff}).rowcount
        counts["sessions"] = conn.execute(text(
            "DELETE FROM datagenie_sessions WHERE updated_at < :cutoff"), {"cutoff": cutoff}).rowcount
        counts["request_logs"] = conn.execute(text(
            "DELETE FROM datagenie_request_logs WHERE created_at < :cutoff"), {"cutoff": cutoff}).rowcount
    return counts

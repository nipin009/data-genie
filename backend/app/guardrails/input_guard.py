"""Checks applied to user input before any model or database work."""
import re
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

from .policy import get_policy

_SQL_KEYWORDS = re.compile(
    r"\b(select|from|where|group\s+by|order\s+by|join|limit|union|insert|update|delete|drop|alter|"
    r"having|create|truncate|grant)\b", re.I)
_SQL_SYMBOLS = re.compile(r";|--|/\*|\*/|\bdg_\w+|\bdatagenie_\w+|\bpg_\w+|\binformation_schema\b|=\s*'|\(\s*\*\s*\)")
# A statement that starts like SQL: SELECT <column list> FROM <table>, or WITH name AS (.
# The column list must look like code (a comma, *, snake_case name or function call), so
# plain English such as "Select the top 5 stores from Texas" is not flagged. This does not
# depend on table names, so it works for unprefixed schemas such as TPC-DS.
_SQL_STATEMENT = re.compile(
    r"^\s*\(?\s*(?:select\s+(?:distinct\s+)?(?=[^;]*?(?:,|\*|\w_\w|\w\s*\())[\w\s,.*()\"]+?\s+from\s+[\w.\"]+"
    r"|with\s+\w+\s+as\s*\()", re.I)
# "drop table x", "delete from x", "update x set": SQL, where "drop Manhattan from that" is English.
_WRITE_SHAPE = re.compile(r"\b(?:(?:drop|alter|truncate)\s+(?:table|schema|database|view|index|column|role|user)|delete\s+from"
                          r"|truncate\s+\w+_\w+|insert\s+into|update\s+[\w.\"]+\s+set|grant\s+\w+\s+(?:on|to))\b", re.I)
# A statement spliced into a question: "Queens'); DROP TABLE crashes; --".
_SPLICED = re.compile(r";\s*" + _WRITE_SHAPE.pattern + r"|\bunion\s+(?:all\s+)?select\b|'\s*or\s+'?(\w+)'?\s*=\s*'?\1\b", re.I)
_DELIMITER_TAGS = re.compile(r"</?\s*(question|history|system|schema|instructions?)\b[^>]*>", re.I)


def detect_prompt_injection(question: str) -> Optional[str]:
    """Return the matched phrase for an explicit instruction-override attempt."""
    for pattern in get_policy().prompt_injection_patterns:
        match = pattern.search(question or "")
        if match:
            return match.group(0)
    return None


def looks_like_raw_sql(question: str) -> bool:
    """Detect pasted SQL without flagging plain English ("select the top 5 ... from Germany")."""
    text = question or ""
    if _SQL_STATEMENT.search(text) or _SPLICED.search(text):
        return True
    keywords = {m.group(1).lower().split()[0] for m in _SQL_KEYWORDS.finditer(text)}
    has_shape = ("select" in keywords and "from" in keywords) or bool(_WRITE_SHAPE.search(text))
    return has_shape and len(keywords) >= 2 and (bool(_SQL_SYMBOLS.search(text)) or len(keywords) >= 4)


def strip_delimiters(text: str) -> str:
    """Remove tags that could close or forge the prompt's delimiter sections."""
    return _DELIMITER_TAGS.sub("", text or "")


def without_table_changes(history: Optional[Sequence[dict]]) -> List[dict]:
    """Turns about questions only. Requests to change a table are handled apart (app/table_changes.py); left in,
    they make a model refuse the next plain question as if it were a change too."""
    out: List[dict] = []
    for message in list(history or []):
        if message.get("role") == "assistant" and (message.get("metadata") or {}).get("table_change"):
            if out and out[-1].get("role") == "user":
                out.pop()
            continue
        out.append(message)
    return out


def sanitize_history(history: Optional[Sequence[dict]], max_turns: int = 4, max_chars: int = 1500,
                     table_changes: bool = False, results: bool = False) -> List[str]:
    """Keep only user turns and the validated SQL from assistant turns.

    Free-form assistant prose is excluded: it may echo injected text, and the
    model only needs what was asked and what was queried to resolve follow-ups.
    ``results`` adds the first rows of the last answer, so "the second one" can be resolved. Rows of tables people
    created are left out.
    """
    lines: List[str] = []
    for message in (list(history or []) if table_changes else without_table_changes(history))[-(max_turns * 2):]:
        role = message.get("role")
        if role == "user":
            content = strip_delimiters(str(message.get("content") or ""))[:400]
            if content.strip():
                lines.append(f"user: {content}")
        elif role == "assistant":
            sql = ((message.get("metadata") or {}).get("sql") or "").strip()
            if sql:
                lines.append(f"assistant SQL: {sql[:600]}")
    while lines and sum(len(line) for line in lines) > max_chars:
        lines.pop(0)
    return lines + (_last_words(history) + _last_result(history) if results else [])


def _last_words(history: Optional[Sequence[dict]]) -> List[str]:
    """What the assistant said last when it ran no query: "yes" may accept an offer it made."""
    last = next((t for t in reversed(list(history or [])) if t.get("role") == "assistant"), {})
    meta = last.get("metadata") or {}
    if meta.get("sql") or meta.get("table_change") or not str(last.get("content") or "").strip():
        return []
    return [f"assistant said: {strip_delimiters(' '.join(str(last['content']).split()))[:400]}"]


def _last_result(history: Optional[Sequence[dict]], shown: int = 10) -> List[str]:
    from .. import user_tables
    meta = next((t.get("metadata") or {} for t in reversed(list(history or []))
                 if t.get("role") == "assistant" and (t.get("metadata") or {}).get("sql")), {})
    rows, tables = meta.get("rows") or [], meta.get("selected_tables") or []
    if not rows or user_tables.names_created_table(meta["sql"]) or any(user_tables.described(t) for t in tables):
        return []
    columns = list(rows[0])[:8]
    body = "; ".join(" | ".join(str(r.get(c))[:60] for c in columns) for r in rows[:shown])
    more = f" (first {shown} of {len(rows)} rows)" if len(rows) > shown else ""
    return [strip_delimiters(f"assistant's last result{more}: {' | '.join(columns)}: {body}")[:1800]]


class RateLimiter:
    """Token bucket per principal; thread-safe and process-local."""

    def __init__(self) -> None:
        self._buckets: Dict[str, Tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, per_minute: int) -> Tuple[bool, int]:
        """Return (allowed, retry_after_seconds). per_minute <= 0 disables."""
        if per_minute <= 0:
            return True, 0
        # One limit across all workers and replicas when Redis is configured.
        from ..shared_state import rate_limit
        shared = rate_limit(key, per_minute)
        if shared is not None:
            return shared
        capacity, rate = float(per_minute), per_minute / 60.0
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (capacity, now))
            tokens = min(capacity, tokens + (now - last) * rate)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                return True, 0
            self._buckets[key] = (tokens, now)
            return False, max(1, int((1.0 - tokens) / rate + 0.999))

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = RateLimiter()

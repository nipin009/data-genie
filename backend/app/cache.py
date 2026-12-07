"""Small thread-safe LRU caches with TTL for validated SQL and query results.

Cache keys always include the schema version, the guardrail policy version and
the database URL, so a schema change, a policy change, or a different database
never serves stale entries. A cached SQL entry is re-validated before use.

With REDIS_URL set, each cache has a shared second layer in Redis, so every
worker and replica benefits from a query validated once; the in-process LRU
stays as the first layer. Values are JSON, never pickled.
"""
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Optional


class TTLCache:
    def __init__(self, max_size: int, ttl_seconds: float, namespace: str = "") -> None:
        self.namespace = namespace
        self.max_size = max_size
        self.ttl = ttl_seconds
        self._data: "OrderedDict[str, tuple]" = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def configure(self, max_size: int, ttl_seconds: float) -> None:
        with self._lock:
            self.max_size, self.ttl = max_size, ttl_seconds
            while len(self._data) > max(0, max_size):
                self._data.popitem(last=False)

    def get(self, key: str) -> Optional[Any]:
        if self.max_size <= 0:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is not None and not (self.ttl > 0 and now - item[0] > self.ttl):
                self._data.move_to_end(key)
                self.hits += 1
                return item[1]
            if item is not None:
                self._data.pop(key, None)
        shared = self._shared_get(key)
        with self._lock:
            if shared is None:
                self.misses += 1
                return None
            self.hits += 1
            self._data[key] = (now, shared)
            self._data.move_to_end(key)
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)
        return shared

    def _shared_key(self, key: str) -> str:
        from .shared_state import PREFIX
        return f"{PREFIX}cache:{self.namespace}:{key}"

    def _shared_get(self, key: str) -> Optional[Any]:
        if not self.namespace:
            return None
        from .shared_state import call
        raw = call(lambda r: r.get(self._shared_key(key)))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def _shared_set(self, key: str, value: Any) -> None:
        if not self.namespace:
            return
        from .shared_state import call
        try:
            raw = json.dumps(value, default=str)
        except (TypeError, ValueError):
            return
        ttl = int(self.ttl) if self.ttl > 0 else 86400
        call(lambda r: r.set(self._shared_key(key), raw, ex=ttl))

    def set(self, key: str, value: Any) -> None:
        if self.max_size <= 0:
            return
        with self._lock:
            self._data[key] = (time.monotonic(), value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)
        self._shared_set(key, value)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)
        if self.namespace:
            from .shared_state import call
            call(lambda r: r.delete(self._shared_key(key)))

    def clear(self, shared: bool = True) -> None:
        with self._lock:
            self._data.clear()
        if shared and self.namespace:
            from .shared_state import call, PREFIX

            def wipe(r):
                for k in r.scan_iter(match=f"{PREFIX}cache:{self.namespace}:*", count=500):
                    r.delete(k)
            call(wipe)

    def __len__(self) -> int:
        return len(self._data)


sql_cache = TTLCache(1000, 86400, namespace="sql")
result_cache = TTLCache(256, 300, namespace="result")
# Bumped after admin mutations so result-cache keys change immediately. With
# Redis the epoch is shared, so a mutation on one replica invalidates all.
_data_epoch = 0


def _current_epoch() -> str:
    """Shared epoch when Redis is reachable (a missing counter is 0), else this process's.

    The two are kept in separate namespaces ("r"/"l") so a key built from one can
    never collide with a key built from the other after Redis comes or goes.
    """
    from .shared_state import PREFIX, call
    shared = call(lambda r: r.get(PREFIX + "counter:data_epoch") or "0")
    return f"r{shared}" if shared is not None else f"l{_data_epoch}"


def bump_data_epoch() -> None:
    global _data_epoch
    from .shared_state import incr
    _data_epoch += 1
    incr("data_epoch")
    result_cache.clear()


def clear_all_caches() -> None:
    sql_cache.clear()
    result_cache.clear()


def configure_from_settings(settings) -> None:
    sql_cache.configure(settings.SQL_CACHE_SIZE, settings.SQL_CACHE_TTL_SECONDS)
    result_cache.configure(settings.RESULT_CACHE_SIZE, settings.RESULT_CACHE_TTL_SECONDS)


def normalize_question(question: str) -> str:
    return re.sub(r"\s+", " ", (question or "").strip().lower()).rstrip("?.! ")


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _business_date() -> str:
    from .timeutil import today
    return today().isoformat()


def sql_cache_key(question: str, history_lines: list, schema_version: str, policy_version: str,
                  db_url: str, model: str, role: str) -> str:
    # Today's date is part of the key: relative ranges such as "last month"
    # resolve to different bounds on a different day.
    return _digest("sql", normalize_question(question), history_lines, schema_version, policy_version,
                   db_url, model, role, _business_date())


_VOLATILE = re.compile(r"\b(now|current_date|current_timestamp|localtimestamp)\b|date\('now'", re.I)


def result_cache_key(sql: str, schema_version: str, db_url: str, scope: str = "") -> str:
    """``scope`` separates results by viewer (principal and role) when RLS is in use."""
    volatile = _business_date() if _VOLATILE.search(sql or "") else ""
    return _digest("result", sql, schema_version, db_url, _current_epoch(), volatile, scope)

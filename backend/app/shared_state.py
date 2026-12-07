"""State shared across API workers and replicas, in Redis (REDIS_URL).

Without REDIS_URL everything stays per process, which is right for one
development process. With several gunicorn workers or replicas, set REDIS_URL so
that:

- the per-principal rate limit is one limit, not one per process;
- validated SQL and query results are cached once for every worker
  (each process keeps a small in-memory first layer);
- the local model's concurrency budget is one budget for the shared GPU;
- the kill switch and the data epoch apply everywhere at once.

Redis is an accelerator, not a dependency for correctness: if it is unreachable
the code logs once, falls back to per-process behaviour for a cooldown, and
retries later. A Redis outage never fails a user request.
"""
import threading
import time
import uuid
from typing import Any, Optional, Tuple

from .logging_config import log

PREFIX = "datagenie:"
_client_lock = threading.Lock()
_client: Any = None
_client_url: Optional[str] = None
_down_until = 0.0
_COOLDOWN = 30.0


def _url() -> str:
    try:
        from .config import get_settings
        return getattr(get_settings(), "REDIS_URL", "") or ""
    except Exception:
        return ""


def client():
    """A Redis client, or None when Redis is not configured or recently unreachable."""
    global _client, _client_url
    url = _url()
    if not url or time.monotonic() < _down_until:
        return None
    with _client_lock:
        if _client is None or _client_url != url:
            import redis
            _client = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5,
                                           health_check_interval=30, decode_responses=True)
            _client_url = url
        return _client


def mark_down(exc: Exception) -> None:
    """Fall back to per-process state for a cooldown after a Redis error."""
    global _down_until
    if time.monotonic() >= _down_until:
        log.warning("Redis unavailable (%s); using per-process state for %ds", type(exc).__name__, int(_COOLDOWN))
    _down_until = time.monotonic() + _COOLDOWN


def reset() -> None:
    global _client, _client_url, _down_until
    with _client_lock:
        _client, _client_url, _down_until = None, None, 0.0


def available() -> bool:
    r = client()
    if r is None:
        return False
    try:
        return bool(r.ping())
    except Exception as exc:
        mark_down(exc)
        return False


def call(fn, default=None):
    """Run fn(redis) and return its value; on any Redis error, mark down and return default."""
    r = client()
    if r is None:
        return default
    try:
        return fn(r)
    except Exception as exc:
        mark_down(exc)
        return default


# ---- rate limiting: token bucket per principal, atomic in Lua --------------------
_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local state = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(state[1]) or capacity
local ts = tonumber(state[2]) or now
tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)
local allowed = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
end
redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', key, math.ceil(capacity / rate) + 60)
return {allowed, tostring(tokens)}
"""


def rate_limit(principal: str, per_minute: int) -> Optional[Tuple[bool, int]]:
    """(allowed, retry_after) from the shared bucket, or None to use the local limiter."""
    rate = per_minute / 60.0

    def run(r):
        allowed, tokens = r.eval(_BUCKET_LUA, 1, PREFIX + "rate:" + principal, per_minute, rate, time.time())
        if int(allowed):
            return True, 0
        return False, max(1, int((1.0 - float(tokens)) / rate + 0.999))
    return call(run)


# ---- distributed semaphore with expiring leases ----------------------------------
_ACQUIRE_LUA = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local now = tonumber(ARGV[2])
local lease_until = tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
if redis.call('ZCARD', key) < limit then
  redis.call('ZADD', key, lease_until, ARGV[4])
  redis.call('EXPIRE', key, 3600)
  return 1
end
return 0
"""


class SharedSemaphore:
    """Counting semaphore shared through Redis, with the BoundedSemaphore interface.

    Each holder takes a lease that expires on its own, so a crashed worker can
    never leak a slot for longer than ``lease_seconds``. Falls back to the
    process-local semaphore whenever Redis is unavailable.
    """

    def __init__(self, name: str, limit: int, lease_seconds: float, local: threading.BoundedSemaphore):
        self.key, self.limit, self.lease, self.local = PREFIX + "sem:" + name, max(1, limit), lease_seconds, local
        self._held = threading.local()

    def acquire(self, timeout: float = -1) -> bool:
        deadline = time.monotonic() + (timeout if timeout and timeout > 0 else 0)
        token = uuid.uuid4().hex
        while True:
            now = time.time()
            got = call(lambda r: r.eval(_ACQUIRE_LUA, 1, self.key, self.limit, now, now + self.lease, token))
            if got is None:  # Redis unavailable: per-process budget
                ok = self.local.acquire(timeout=max(0.0, deadline - time.monotonic()))
                self._held.token, self._held.local = None, ok
                return ok
            if int(got):
                self._held.token, self._held.local = token, False
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def release(self) -> None:
        if getattr(self._held, "local", False):
            self._held.local = False
            self.local.release()
            return
        token = getattr(self._held, "token", None)
        if token:
            self._held.token = None
            call(lambda r: r.zrem(self.key, token))


# ---- small shared flags and counters ---------------------------------------------
def get_flag(name: str) -> Optional[str]:
    return call(lambda r: r.get(PREFIX + "flag:" + name))


def set_flag(name: str, value: Optional[str]) -> bool:
    def run(r):
        if value is None:
            r.delete(PREFIX + "flag:" + name)
        else:
            r.set(PREFIX + "flag:" + name, value)
        return True
    return bool(call(run, False))


def incr(name: str) -> Optional[int]:
    return call(lambda r: int(r.incr(PREFIX + "counter:" + name)))


def get_counter(name: str) -> Optional[int]:
    value = call(lambda r: r.get(PREFIX + "counter:" + name))
    return int(value) if value is not None else None

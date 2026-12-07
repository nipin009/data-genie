"""Prometheus metrics (GET /metrics, text exposition format).

What is measured (names are stable; dashboards and alerts depend on them):

- datagenie_http_requests_total{path,status}
- datagenie_http_request_seconds{path}                  histogram
- datagenie_inflight_requests                           gauge (this process)
- datagenie_shed_requests_total                         load-shedding 503s
- datagenie_questions_total{classification,outcome,provider}
- datagenie_question_seconds{classification}            histogram, end to end
- datagenie_node_seconds{node}                          histogram per graph node
- datagenie_llm_calls_total{provider} / datagenie_llm_tokens_total{provider}
- datagenie_guardrail_total{code}                       every guardrail / error code
- datagenie_cache_total{result="hit|miss"}
- datagenie_feedback_total{rating}
- datagenie_kill_switch_enabled                         1 = SQL generation on

With REDIS_URL, counters and histograms are kept in Redis, so every worker and
replica reports the same cluster-wide totals: scrape the service once (one
target), not each pod. Without Redis they are per process.
"""
import threading
from typing import Dict, Iterable, List, Optional, Tuple

from . import shared_state

LabelSet = Tuple[Tuple[str, str], ...]
_REDIS_KEY = shared_state.PREFIX + "metrics"
_SECONDS_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120)

_HELP = {
    "datagenie_http_requests_total": ("counter", "HTTP requests by path and status."),
    "datagenie_http_request_seconds": ("histogram", "HTTP request latency."),
    "datagenie_shed_requests_total": ("counter", "Requests rejected by load shedding (503)."),
    "datagenie_questions_total": ("counter", "Questions answered, by classification, outcome and provider."),
    "datagenie_question_seconds": ("histogram", "End-to-end question latency."),
    "datagenie_node_seconds": ("histogram", "Latency per workflow node."),
    "datagenie_llm_calls_total": ("counter", "Model calls."),
    "datagenie_llm_tokens_total": ("counter", "Model tokens (prompt + output)."),
    "datagenie_guardrail_total": ("counter", "Guardrail and error codes raised."),
    "datagenie_cache_total": ("counter", "SQL cache lookups."),
    "datagenie_feedback_total": ("counter", "User feedback by rating."),
}

_lock = threading.Lock()
_values: Dict[str, float] = {}
_inflight = 0


def _labels(**labels: str) -> LabelSet:
    return tuple(sorted((k, str(v)) for k, v in labels.items()))


def _field(name: str, labels: LabelSet) -> str:
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in labels)
    return f"{name}{{{inner}}}" if inner else name


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:120]


def _apply(increments: Dict[str, float]) -> None:
    if not increments:
        return

    def to_redis(r):
        pipe = r.pipeline(transaction=False)
        for field, amount in increments.items():
            pipe.hincrbyfloat(_REDIS_KEY, field, amount)
        pipe.execute()
        return True
    if shared_state.call(to_redis, False):
        return
    with _lock:
        for field, amount in increments.items():
            _values[field] = _values.get(field, 0.0) + amount


def _counter(acc: Dict[str, float], name: str, amount: float = 1.0, **labels: str) -> None:
    field = _field(name, _labels(**labels))
    acc[field] = acc.get(field, 0.0) + amount


def _histogram(acc: Dict[str, float], name: str, seconds: float, **labels: str) -> None:
    base = _labels(**labels)
    for bound in _SECONDS_BUCKETS:
        if seconds <= bound:
            _counter_field(acc, _field(name + "_bucket", base + (("le", _fmt(bound)),)))
    _counter_field(acc, _field(name + "_bucket", base + (("le", "+Inf"),)))
    _counter_field(acc, _field(name + "_count", base))
    _counter_field(acc, _field(name + "_sum", base), seconds)


def _counter_field(acc: Dict[str, float], field: str, amount: float = 1.0) -> None:
    acc[field] = acc.get(field, 0.0) + amount


def _fmt(value: float) -> str:
    return "%g" % value


# ---- recording ---------------------------------------------------------------
def http_request(path: str, status: int, seconds: float) -> None:
    acc: Dict[str, float] = {}
    _counter(acc, "datagenie_http_requests_total", path=path, status=str(status))
    _histogram(acc, "datagenie_http_request_seconds", seconds, path=path)
    _apply(acc)


def shed() -> None:
    acc: Dict[str, float] = {}
    _counter(acc, "datagenie_shed_requests_total")
    _apply(acc)


def inflight(delta: int) -> int:
    global _inflight
    with _lock:
        _inflight += delta
        return _inflight


def question(result: dict, seconds: float) -> None:
    trace = result.get("trace") or {}
    provider = (result.get("model") or "none").split(":", 1)[0]
    classification = result.get("classification") or "unknown"
    code = result.get("error_code")
    outcome = "error" if code else ("answered" if result.get("sql") else "replied")
    acc: Dict[str, float] = {}
    _counter(acc, "datagenie_questions_total", classification=classification, outcome=outcome, provider=provider)
    _histogram(acc, "datagenie_question_seconds", seconds, classification=classification)
    for node, ms in (trace.get("timings") or {}).items():
        _histogram(acc, "datagenie_node_seconds", float(ms) / 1000.0, node=node)
    if trace.get("llm_calls"):
        _counter(acc, "datagenie_llm_calls_total", float(trace["llm_calls"]), provider=provider)
        _counter(acc, "datagenie_llm_tokens_total", float(trace.get("llm_tokens") or 0), provider=provider)
    codes = set(trace.get("guardrail_codes") or [])
    if code:
        codes.add(code)
    for c in codes:
        _counter(acc, "datagenie_guardrail_total", code=c)
    _counter(acc, "datagenie_cache_total", result="hit" if trace.get("cache_hit") else "miss")
    _apply(acc)


def feedback(rating: str) -> None:
    acc: Dict[str, float] = {}
    _counter(acc, "datagenie_feedback_total", rating=rating)
    _apply(acc)


# ---- exposition --------------------------------------------------------------
def _snapshot() -> Dict[str, float]:
    shared = shared_state.call(lambda r: r.hgetall(_REDIS_KEY))
    if shared is not None:
        return {k: float(v) for k, v in shared.items()}
    with _lock:
        return dict(_values)


def _family(field: str) -> str:
    name = field.split("{", 1)[0]
    for suffix in ("_bucket", "_count", "_sum"):
        if name.endswith(suffix) and name[: -len(suffix)] in _HELP:
            return name[: -len(suffix)]
    return name


def render(extra_gauges: Optional[Iterable[Tuple[str, str, float]]] = None) -> str:
    values = _snapshot()
    by_family: Dict[str, List[Tuple[str, float]]] = {}
    for field, value in values.items():
        by_family.setdefault(_family(field), []).append((field, value))
    lines: List[str] = []
    for family in sorted(by_family):
        kind, text = _HELP.get(family, ("untyped", family))
        lines.append(f"# HELP {family} {text}")
        lines.append(f"# TYPE {family} {kind}")
        for field, value in sorted(by_family[family]):
            lines.append(f"{field} {value:g}")
    lines.append("# HELP datagenie_inflight_requests Questions being answered by this process.")
    lines.append("# TYPE datagenie_inflight_requests gauge")
    lines.append(f"datagenie_inflight_requests {inflight(0)}")
    for name, text, value in extra_gauges or []:
        lines.append(f"# HELP {name} {text}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name} {value:g}")
    return "\n".join(lines) + "\n"


def reset() -> None:
    global _inflight
    with _lock:
        _values.clear()
        _inflight = 0
    shared_state.call(lambda r: r.delete(_REDIS_KEY))

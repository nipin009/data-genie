"""Per-request trace: node timings, LLM calls/tokens, cache use, guardrail events.

The trace is stored in a registry keyed by request id and also bound to a
ContextVar. Graph nodes re-bind it at entry (they may run in worker threads),
so LLM calls made anywhere inside a node are attributed to the right request.
"""
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional


@dataclass
class RequestTrace:
    request_id: str
    timings: Dict[str, float] = field(default_factory=dict)
    llm_calls: int = 0
    llm_tokens: int = 0
    # Prompt tokens the provider served from its prompt cache (a stable prompt prefix).
    llm_cached_tokens: int = 0
    llm_ms: float = 0.0
    llm_purposes: List[str] = field(default_factory=list)
    cache_hit: bool = False
    guardrail_codes: List[str] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)
    deadline_s: float = 0.0  # 0 = no overall request deadline
    provider: Optional[str] = None  # model provider chosen for this request (None = default)
    model: Optional[str] = None  # hosted model that answered last (the backup model may have taken over)
    principal: str = "local"         # who asked; used for logs and database row-level security
    role: str = "local"
    # Streaming listener for out-of-band notices (e.g. waiting for a model quota); never serialized.
    on_event: Optional[Callable[[str, Dict[str, Any]], None]] = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def remaining(self) -> Optional[float]:
        """Seconds left before the request deadline, or None when there is none."""
        if not self.deadline_s:
            return None
        return self.deadline_s - (time.monotonic() - self.started)

    def add_timing(self, node: str, ms: float) -> None:
        with self._lock:
            self.timings[node] = round(self.timings.get(node, 0.0) + ms, 1)

    def add_llm(self, purpose: str, ms: float, prompt_tokens: int = 0, output_tokens: int = 0) -> None:
        with self._lock:
            self.llm_calls += 1
            self.llm_tokens += int(prompt_tokens or 0) + int(output_tokens or 0)
            self.llm_ms += ms
            self.llm_purposes.append(purpose)

    def add_cached_tokens(self, tokens: int) -> None:
        with self._lock:
            self.llm_cached_tokens += int(tokens or 0)

    def notify(self, kind: str, payload: Dict[str, Any]) -> None:
        """Tell a streaming client about something happening inside a step; never fails the request."""
        listener = self.on_event
        if listener is None:
            return
        try:
            listener(kind, payload)
        except Exception:
            pass

    def add_guardrail(self, code: Optional[str]) -> None:
        if code:
            with self._lock:
                self.guardrail_codes.append(code)

    def as_dict(self) -> Dict[str, Any]:
        return {"request_id": self.request_id, "provider": self.provider, "timings": dict(self.timings), "llm_calls": self.llm_calls,
                "llm_tokens": self.llm_tokens, "llm_cached_tokens": self.llm_cached_tokens,
                "llm_ms": round(self.llm_ms, 1),
                "llm_purposes": list(self.llm_purposes), "cache_hit": self.cache_hit,
                "guardrail_codes": list(self.guardrail_codes)}


_current: ContextVar[Optional[RequestTrace]] = ContextVar("data_genie_trace", default=None)
_registry: Dict[str, RequestTrace] = {}
_registry_lock = threading.Lock()


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def start_trace(request_id: Optional[str] = None, deadline_s: Optional[float] = None,
                provider: Optional[str] = None, principal: str = "local", role: str = "local") -> RequestTrace:
    if deadline_s is None:
        try:
            from .config import get_settings
            deadline_s = float(get_settings().REQUEST_DEADLINE_SECONDS or 0)
        except Exception:
            deadline_s = 0.0
    trace = RequestTrace(request_id or new_request_id(), deadline_s=deadline_s, provider=provider,
                         principal=principal, role=role)
    with _registry_lock:
        _registry[trace.request_id] = trace
    _current.set(trace)
    return trace


def end_trace(request_id: str) -> None:
    with _registry_lock:
        _registry.pop(request_id, None)
    # Clear it as the current trace too, so work that runs later on this thread
    # (another request in a reused worker) never inherits its deadline or model.
    current = _current.get()
    if current is not None and current.request_id == request_id:
        _current.set(None)


def bind(request_id: Optional[str]) -> Optional[RequestTrace]:
    trace = _registry.get(request_id or "")
    if trace is not None:
        _current.set(trace)
    return trace


def current_trace() -> Optional[RequestTrace]:
    return _current.get()


@contextmanager
def timed(node: str, request_id: Optional[str] = None) -> Iterator[Optional[RequestTrace]]:
    trace = bind(request_id) if request_id else current_trace()
    started = time.perf_counter()
    try:
        yield trace
    finally:
        if trace is not None:
            trace.add_timing(node, (time.perf_counter() - started) * 1000)

"""FastAPI entrypoint: chat, clarify, history, health, schema endpoints.

- POST /api/chat            -> full JSON answer (runs LangGraph workflow)
- POST /api/chat/stream     -> SSE: one status event per workflow step, then the final payload;
                               a client disconnect cancels the in-flight database query
- POST /api/clarify         -> answer pending clarification questions, re-runs workflow
- GET  /api/history/{id}    -> conversation history
- GET  /api/schema          -> live introspected schema (tables, FK graph)
- GET  /healthz             -> health

Errors returned to clients carry a stable code and a request id; raw exception
text is logged and written to the audit record only.
"""
import asyncio
import json
import os
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from typing import AsyncIterator, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import conversation_store as store
from .auth import authenticate, authorize
from .cache import bump_data_epoch
from .config import get_settings
from .graph import get_schema_snapshot, reset_schema_cache, run_question, run_question_stream
from .guardrails.input_guard import rate_limiter
from .logging_config import log, setup_logging
from .schemas import (ChatRequest, ChatResponse, ChartSpec, ClarifyRequest, ConversationHistory,
                      ExplainSqlRequest, FeedbackRequest, RenameConversationRequest, MutationPreviewRequest, MutationPreviewResponse,
                      MutationConfirmRequest, MutationConfirmResponse, TableChangeDecision)
from . import data_refresh, telemetry
from .ops_state import kill_switch_state, set_kill_switch
from .trace import new_request_id
from .user_tables_api import router as user_tables_router

settings = get_settings()
setup_logging(settings.LOG_LEVEL, settings.LOG_FORMAT)


def _warm_value_index() -> None:
    try:
        from .entity_resolution import warm_value_cache
        loaded = warm_value_cache(get_schema_snapshot())
        log.info("value index warmed for %d columns", loaded)
        if get_settings().AGENT_LOOP != "off":
            from . import value_index
            value_index.load(get_schema_snapshot())
    except Exception:
        log.warning("value index warm-up skipped", exc_info=True)


def _wait_for_model() -> None:
    """Exit at startup if the configured model never becomes available (D1)."""
    runtime = get_settings()
    required = runtime.STARTUP_REQUIRE_MODEL
    if required is None:
        required = runtime.APP_ENV == "production"
    if not required:
        return
    from .llm import clear_llm_runtime_cache, has_llm_runtime
    deadline = time.monotonic() + runtime.STARTUP_MODEL_WAIT_SECONDS
    while time.monotonic() < deadline:
        clear_llm_runtime_cache()
        if has_llm_runtime():
            return
        time.sleep(2)
    raise RuntimeError(f"model {runtime.LLM_PROVIDER}:{runtime.LLM_MODEL} is not available after "
                       f"{runtime.STARTUP_MODEL_WAIT_SECONDS}s; refusing to start")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    runtime = get_settings()
    # Threads for synchronous endpoints: enough for the in-flight cap plus
    # cheap endpoints, so a burst is shed with 503s instead of queueing.
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = max(40, runtime.MAX_INFLIGHT_REQUESTS + 16)
    await run_in_threadpool(_wait_for_model)
    warm = None
    if runtime.VALUE_INDEX_WARM_ON_STARTUP:
        warm = threading.Thread(target=_warm_value_index, name="value-index-warmup", daemon=True)
        warm.start()
    stop_refresh = threading.Event()
    if runtime.DATA_REFRESH_HOURS > 0:
        threading.Thread(target=data_refresh.watch, args=(stop_refresh,), name="data-refresh-watch", daemon=True).start()
    log.info("Data Genie API started (pid %d, env %s)", os.getpid(), runtime.APP_ENV)
    yield
    stop_refresh.set()
    if warm is not None:
        warm.join(timeout=1)


app = FastAPI(title="Data Genie — Text-to-SQL", version="1.3.0", lifespan=lifespan)
app.include_router(user_tables_router)

# ---- load shedding ------------------------------------------------------------
_inflight_lock = threading.Lock()
_inflight = 0


@contextmanager
def question_slot():
    """Bound questions answered at once by this process; extra ones get a fast 503."""
    global _inflight
    limit = get_settings().MAX_INFLIGHT_REQUESTS
    with _inflight_lock:
        if limit > 0 and _inflight >= limit:
            telemetry.shed()
            raise HTTPException(503, "The service is busy. Please retry in a few seconds.",
                                headers={"Retry-After": "5"})
        _inflight += 1
    telemetry.inflight(+1)
    try:
        yield
    finally:
        with _inflight_lock:
            _inflight -= 1
        telemetry.inflight(-1)

RATE_LIMITED_PATHS = {"/api/chat", "/api/chat/stream", "/api/clarify", "/api/explain-sql"}


def _cors_origins() -> list:
    """Keep local browser origins out of production credentialed CORS."""
    origins = {settings.FRONTEND_ORIGIN}
    if settings.APP_ENV != "production":
        origins.update({"http://localhost:3000", "http://127.0.0.1:3000"})
    return sorted(origins)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID", "Retry-After"],
)


@app.middleware("http")
async def api_auth(request, call_next):
    """Authenticate, authorize, rate-limit, and tag each request with an id."""
    request.state.request_id = new_request_id()
    if request.url.path in {"/healthz", "/readyz"}:
        return await call_next(request)
    if request.url.path == "/metrics":
        token = get_settings().METRICS_TOKEN
        if token and request.headers.get("Authorization") != f"Bearer {token}":
            return JSONResponse(status_code=401, content={"detail": "metrics token required"})
        return await call_next(request)
    started = time.perf_counter()
    try:
        admin_only = request.url.path.startswith(("/api/dashboard", "/api/admin"))
        identity = authenticate(request)
        authorize(identity, *(("admin",) if admin_only else ("analyst", "admin")))
        request.state.role = identity.role
        request.state.principal = identity.principal
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers or {})
    if request.method == "POST" and request.url.path in RATE_LIMITED_PATHS:
        allowed, retry_after = rate_limiter.allow(request.state.principal, get_settings().RATE_LIMIT_PER_MINUTE)
        if not allowed:
            return JSONResponse(status_code=429,
                                content={"detail": "Too many requests. Please wait and try again.",
                                         "error_code": "rate_limited"},
                                headers={"Retry-After": str(retry_after)})
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    path = request.scope.get("route").path if request.scope.get("route") is not None else "unmatched"
    if get_settings().METRICS_ENABLED:
        await run_in_threadpool(telemetry.http_request, path, response.status_code, time.perf_counter() - started)
    if path.startswith(("/api/dashboard", "/api/admin")):
        # Who looked at audit data or used admin controls has its own trail.
        await run_in_threadpool(_record_admin_access, request, f"{request.method} {path}",
                                f"status={response.status_code}")
    return response


def _record_admin_access(request: Request, action: str, detail: str) -> None:
    try:
        store.record_admin_access(request.state.principal, request.state.role, action, detail)
    except Exception:
        log.exception("admin audit logging failed")


@app.get("/metrics", include_in_schema=False)
def metrics():
    """Prometheus scrape endpoint (see app/telemetry.py for the metric names)."""
    enabled = 1.0 if kill_switch_state()["enabled"] else 0.0
    body = telemetry.render([("datagenie_kill_switch_enabled", "1 = SQL generation enabled.", enabled)])
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4")


class KillSwitchRequest(BaseModel):
    # null clears the runtime override (back to SQL_GENERATION_ENABLED).
    enabled: Optional[bool] = None
    reason: str = Field("", max_length=200)


@app.get("/api/admin/kill-switch")
def get_kill_switch():
    return kill_switch_state()


@app.post("/api/admin/kill-switch")
def post_kill_switch(req: KillSwitchRequest, request: Request):
    state = set_kill_switch(req.enabled, req.reason, by=request.state.principal)
    log.warning("kill switch set to %s by %s", state, request.state.principal)
    return state


class VerifiedExampleRequest(BaseModel):
    message_id: str = Field(..., min_length=1, max_length=64)
    # The question as it should be stored; defaults to the one that was asked.
    question: Optional[str] = Field(None, max_length=500)
    tags: List[str] = Field(default_factory=list, max_length=8)


@app.post("/api/admin/verified-examples")
def add_verified_example(req: VerifiedExampleRequest, request: Request):
    """Confirm an answer: its question and SQL join the verified examples (checked first)."""
    from .verified_bank import Rejected, add_example
    message = store.answered_message(req.message_id)
    if message is None:
        raise HTTPException(404, "No such answer.")
    if message.get("classification") not in (None, "in_scope") or not message.get("sql"):
        raise HTTPException(400, "Only an answered question with SQL can become a verified example.")
    question = (req.question or message.get("question") or "").strip()
    try:
        entry = add_example(question, message["sql"], req.tags, added_by=request.state.principal,
                            source=f"message:{req.message_id}")
    except Rejected as exc:
        raise HTTPException(422, str(exc))
    return {"status": "added", "example": entry}


@app.get("/api/dashboard/admin-audit")
def dashboard_admin_audit(limit: int = Query(200, ge=1, le=1000)):
    return {"entries": store.admin_audit(limit)}


def _internal_error(request: Request, what: str) -> HTTPException:
    rid = getattr(request.state, "request_id", "")
    return HTTPException(500, f"{what} failed due to an internal error (request id {rid}).")


def _can_see_details(request: Request) -> bool:
    """Validation detail is for admins, or local development with auth disabled."""
    return get_settings().ALLOW_SQL_PREVIEW and getattr(request.state, "role", None) in ("admin", "local")


def _to_response(cid: str, result: dict, assistant_message_id: Optional[str] = None,
                 request: Optional[Request] = None) -> ChatResponse:
    chart = result.get("chart") or {"type": "table"}
    details = request is None or _can_see_details(request)
    return ChatResponse(
        conversation_id=cid,
        classification=result.get("classification") or "in_scope",
        answer=result.get("answer") or "",
        sql=result.get("sql") if get_settings().ALLOW_SQL_PREVIEW else None,
        columns=result.get("columns") or [],
        rows=result.get("rows") or [],
        row_count=result.get("row_count") or 0,
        truncated=bool(result.get("truncated")),
        chart=ChartSpec(type=chart.get("type", "table"), x=chart.get("x"), y=chart.get("y"),
                        ys=chart.get("ys") or ([chart["y"]] if chart.get("y") else []),
                        series=chart.get("series"), reason=chart.get("reason")),
        clarification_questions=result.get("clarification_questions") or [],
        selected_tables=result.get("selected_tables") or [],
        validation_error=result.get("validation_error") if details else None,
        error_code=result.get("error_code"),
        warnings=result.get("warnings") or [],
        cached=bool(result.get("cached")),
        request_id=result.get("request_id"),
        model=result.get("model"),
        assistant_message_id=assistant_message_id,
        interpretation=result.get("interpretation") or "",
        steps=result.get("steps") or [],
        llm_calls=int(result.get("llm_calls") or 0),
        repaired=bool(result.get("repaired")),
        follow_ups=result.get("follow_ups") or [],
        answer_source=result.get("answer_source"),
        verified_example=result.get("verified_example"),
        consensus=_public_consensus(result.get("consensus")),
        checks=result.get("checks") or [],
        assumptions=result.get("assumptions") or [],
        confidence=result.get("confidence"),
        table_change=result.get("table_change"),
        investigation=_public_steps(result.get("investigation")),
    )


def _public_steps(steps: Optional[list]) -> list:
    """The loop's steps; the queries it tried are shown only where SQL previews are allowed."""
    if get_settings().ALLOW_SQL_PREVIEW:
        return steps or []
    return [{k: v for k, v in step.items() if k != "sql"} for step in steps or []]


def _public_consensus(consensus: Optional[dict]) -> Optional[dict]:
    """The other candidate's SQL is shown only where SQL previews are allowed."""
    if not consensus or get_settings().ALLOW_SQL_PREVIEW or not consensus.get("alternative"):
        return consensus
    return {**consensus, "alternative": {k: v for k, v in consensus["alternative"].items() if k != "sql"}}


def _public_message(message: dict) -> dict:
    """A stored message as the history endpoint returns it: SQL only where previews are allowed."""
    meta = message.get("metadata")
    if not meta or get_settings().ALLOW_SQL_PREVIEW:
        return message
    meta = {k: v for k, v in meta.items() if k != "sql"}
    if meta.get("consensus"):
        meta["consensus"] = _public_consensus(meta["consensus"])
    if meta.get("investigation"):
        meta["investigation"] = _public_steps(meta["investigation"])
    return {**message, "metadata": meta}


def _audit(cid: str, request_text: str, result: Optional[dict], started: float, error: Optional[str] = None,
           principal: Optional[str] = None) -> None:
    """Audit failures must never make an otherwise valid chat response fail."""
    seconds = time.perf_counter() - started
    try:
        if get_settings().METRICS_ENABLED:
            telemetry.question(result or {"error_code": "internal_error"}, seconds)
    except Exception:
        log.exception("metrics recording failed")
    try:
        store.log_request(cid, request_text, result, round(seconds * 1000), error, principal=principal)
    except Exception:
        log.exception("request audit logging failed")


def _starts_new_topic(user_text: str) -> bool:
    """True when a reply to a clarification is really a new, non-data or unsafe request."""
    from .classifier import _deterministic_intent_guard, only_a_guess
    from .guardrails import scope
    from .graph import _capable_model, get_schema_snapshot
    guard = _deterministic_intent_guard(user_text)
    if guard is not None and not (only_a_guess(guard) and _capable_model()):
        return True  # small talk, table questions, injection, writes, PII
    try:
        vocab = scope.schema_vocabulary(get_schema_snapshot())
    except Exception:
        vocab = None
    return bool(vocab) and scope.looks_unrelated(user_text) and not scope.is_grounded(user_text, vocab)


def _clarification_prompt(original_question: str, questions: list, prior_answers: str, new_answers: str) -> str:
    """Build stable context for a follow-up without recursively nesting prompts."""
    parts = [f"Original request: {original_question}"]
    if prior_answers:
        parts.append(f"Earlier clarification: {prior_answers}")
    if questions:
        parts.append("Outstanding questions: " + "; ".join(questions))
    parts.append(f"User clarification: {new_answers}")
    parts.append("(If that is a new question rather than an answer, it replaces the original request.)")
    return "\n".join(parts)


@app.get("/healthz")
def healthz():
    runtime = get_settings()
    from .llm import has_llm_runtime
    return {
        "status": "ok",
        "llm_configured": runtime.LLM_PROVIDER != "none" and bool(runtime.LLM_MODEL),
        "llm_provider": runtime.LLM_PROVIDER,
        "llm_runtime_available": has_llm_runtime(),
        "offline_fallback_enabled": runtime.ALLOW_DETERMINISTIC_FALLBACK,
    }


@app.get("/api/models")
def list_models():
    """Model providers the UI can switch between, and whether each is usable now."""
    from .llm import available_providers
    runtime = get_settings()
    return {"default": runtime.LLM_PROVIDER, "switchable": runtime.LLM_SWITCHABLE,
            "models": available_providers()}


@app.get("/api/domain")
def domain_info():
    """What the connected dataset is about, from the semantic layer: shown on the empty chat screen."""
    from .semantic_layer import get_layer
    layer = get_layer()
    d = layer.domain
    return {"name": d.name, "subject": d.subject, "summary": d.summary,
            "example_questions": list(d.example_questions), "tables": len(layer.tables),
            "as_of": layer.time.as_of or None, "live": layer.time.live}


def _provider(choice: Optional[str]) -> Optional[str]:
    """Validate a request's model choice before any work is done."""
    if not choice:
        return None
    from .llm import provider_available
    runtime = get_settings()
    if choice != runtime.LLM_PROVIDER and not runtime.LLM_SWITCHABLE:
        raise HTTPException(400, "Switching models is disabled on this server.")
    if not provider_available(choice):
        raise HTTPException(503, f"The {choice} model is not available right now. Check /api/models.")
    return choice


@app.get("/readyz")
def readyz():
    """Expose the otherwise confusing no-LLM state before a user sends a query."""
    runtime = get_settings()
    from .llm import has_llm_runtime
    try:
        store.ensure_tables()
    except store.MigrationsPending as exc:
        raise HTTPException(503, f"Database migrations are pending: {exc}")
    except Exception:
        log.exception("readiness memory-store check failed")
        raise HTTPException(503, "The application database is unavailable.")
    if not has_llm_runtime() and not runtime.ALLOW_DETERMINISTIC_FALLBACK:
        raise HTTPException(
            503,
            "Text-to-SQL is not configured. Start Ollama and pull the configured local model, set GOOGLE_API_KEY for "
            "LLM_PROVIDER=gemini, or enable the limited deterministic fallback for demo use.",
        )
    try:
        snap = get_schema_snapshot()
        if not snap.tables:
            raise RuntimeError(f"no tables match TABLE_PREFIX={runtime.TABLE_PREFIX!r}")
    except Exception:
        log.exception("readiness database/schema check failed")
        raise HTTPException(503, "Database or approved analytics schema is unavailable.")
    from . import shared_state
    return {"status": "ready", "mode": "llm" if has_llm_runtime() else "limited_offline",
            "sql_generation": "on" if kill_switch_state()["enabled"] else "off",
            "shared_state": ("redis" if shared_state.available() else "unavailable") if runtime.REDIS_URL else "process"}


def _require_mutation_admin(request) -> None:
    """Writes are opt-in and require real API-key admin authentication."""
    settings = get_settings()
    if not settings.ENABLE_MUTATIONS:
        raise HTTPException(403, "Mutations are disabled. Set ENABLE_MUTATIONS=true to enable the reviewed admin workflow.")
    if not settings.AUTH_ENABLED or getattr(request.state, "role", None) != "admin":
        raise HTTPException(403, "Mutations require AUTH_ENABLED=true and an admin X-API-Key.")


@app.post("/api/admin/mutations/preview", response_model=MutationPreviewResponse)
def preview_mutation(req: MutationPreviewRequest, request: Request):
    """Generate and validate a mutation proposal; it does not execute SQL."""
    _require_mutation_admin(request)
    from .mutations import preview_mutation as build_preview
    try:
        proposal = build_preview(req.instruction)
        return MutationPreviewResponse(proposal_id=proposal.proposal_id, instruction=proposal.instruction,
                                       sql=proposal.sql, summary=proposal.summary, risk=proposal.risk,
                                       expires_at=proposal.expires_at.isoformat())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/admin/mutations/confirm", response_model=MutationConfirmResponse)
def confirm_mutation(req: MutationConfirmRequest, request: Request):
    """Apply exactly one previously reviewed proposal after explicit approval."""
    _require_mutation_admin(request)
    from .mutations import apply_mutation
    try:
        proposal = apply_mutation(req.proposal_id, req.confirmation)
        reset_schema_cache()
        bump_data_epoch()
        return MutationConfirmResponse(proposal_id=proposal.proposal_id, status=proposal.status,
                                       rows_affected=getattr(proposal, "rows_affected", None),
                                       message="Mutation applied after explicit admin confirmation.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/schema")
def api_schema(request: Request):
    try:
        snap = get_schema_snapshot()
        from .user_tables import described
        return {
            "tables": {t: {"columns": [c.name for c in info.columns],
                           "primary_keys": info.primary_keys,
                           "foreign_keys": info.foreign_keys,
                           "row_count": info.row_count,
                           "created": described(t) is not None}
                       for t, info in snap.tables.items()},
            "join_edges": [{"from_table": a, "from_col": b, "to_table": c, "to_col": d}
                           for a, b, c, d in snap.join_edges],
        }
    except Exception:
        log.exception("schema endpoint failed")
        raise _internal_error(request, "Schema introspection")


@app.get("/api/data-refresh")
def get_data_refresh(request: Request):
    """When a live dataset was last synced, and whether a sync is running."""
    try:
        return data_refresh.status()
    except Exception:
        log.exception("refresh status failed")
        raise _internal_error(request, "Reading the update status")


@app.post("/api/admin/data-refresh", status_code=202)
def post_data_refresh():
    """Fetch the changes since the last sync now."""
    if data_refresh.last_sync() is None:
        raise HTTPException(409, "This dataset does not update from a live source.")
    return {"started": data_refresh.start()}


@app.get("/api/data-freshness")
def data_freshness(request: Request):
    """Report the latest observed business timestamp for every approved table."""
    try:
        from .data_freshness import collect_freshness
        from .db import get_engine
        return {"tables": collect_freshness(get_schema_snapshot(), get_engine())}
    except Exception:
        log.exception("data freshness endpoint failed")
        raise _internal_error(request, "Data freshness inspection")


@app.get("/api/dashboard/sessions")
def dashboard_sessions(limit: int = Query(50, ge=1, le=200)):
    return {"sessions": store.dashboard_sessions(limit)}


@app.get("/api/dashboard/logs")
def dashboard_logs(limit: int = Query(100, ge=1, le=500)):
    return {"logs": store.dashboard_logs(limit)}


@app.get("/api/dashboard/metrics")
def dashboard_metrics(limit: int = Query(1000, ge=1, le=5000)):
    """Aggregated request health for the admin operations dashboard."""
    return store.dashboard_metrics(limit)


@app.get("/api/dashboard/analytics")
def dashboard_analytics(limit: int = Query(5000, ge=1, le=20000), bucket: str = Query("day", pattern="^(day|hour)$")):
    """Requests over time and a side-by-side comparison of the models that answered."""
    return store.dashboard_analytics(limit, bucket)


@app.get("/api/conversations")
def list_conversations(request: Request, limit: int = Query(100, ge=1, le=500)):
    """The signed-in principal's own conversations for the chat sidebar."""
    return {"conversations": store.list_conversations(request.state.principal, limit)}


@app.patch("/api/conversations/{cid}")
def rename_conversation(cid: str, req: RenameConversationRequest, request: Request):
    try:
        store.rename_conversation(cid, req.title, request.state.principal, allow_admin=request.state.role == "admin")
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    return {"status": "renamed"}


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: str, request: Request):
    try:
        store.delete_conversation(cid, request.state.principal, allow_admin=request.state.role == "admin")
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    return {"status": "deleted"}


@app.post("/api/explain-sql")
def explain_sql_endpoint(req: ExplainSqlRequest, request: Request):
    """Plain-English explanation of a read-only query, generated only when the user asks for it."""
    if not get_settings().ALLOW_SQL_PREVIEW:
        raise HTTPException(403, "SQL preview is disabled on this server.")
    if not kill_switch_state()["enabled"]:
        raise HTTPException(503, "Model features are switched off by an administrator.")
    import sqlglot
    import sqlglot.expressions as exp
    try:
        statements = [s for s in sqlglot.parse(req.sql) if s is not None]
    except Exception:
        statements = []
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise HTTPException(400, "Only a single SELECT query can be explained.")
    provider = _provider(req.model)
    from .llm import explain_sql
    from .trace import end_trace, start_trace
    from .guardrails.errors import GuardrailError
    trace = start_trace(request.state.request_id, provider=provider, principal=request.state.principal,
                        role=_role(request))
    try:
        text_out = explain_sql(req.sql, req.question)
    except GuardrailError as exc:
        raise HTTPException(503, f"The model could not explain the query right now ({exc.code}).")
    except Exception:
        log.exception("explain-sql failed")
        raise _internal_error(request, "Explaining the query")
    finally:
        end_trace(trace.request_id)
    return {"explanation": text_out, "model": f"{provider or get_settings().LLM_PROVIDER}"}


@app.post("/api/table-changes/{message_id}")
def decide_table_change(message_id: str, req: TableChangeDecision, request: Request):
    """The person's decision on a change proposed in the chat; only the conversation's owner can make it."""
    from . import table_changes
    try:
        return table_changes.decide(message_id, req.decision, request.state.principal, _role(request))
    except table_changes.Undecidable as exc:
        raise HTTPException(409, str(exc))
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@app.post("/api/feedback")
def feedback(req: FeedbackRequest, request: Request):
    """Store a user's up/down quality signal for one assistant response."""
    try:
        store.record_feedback(req.message_id, req.rating, req.comment, request.state.principal,
                              allow_admin=request.state.role == "admin")
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    if get_settings().METRICS_ENABLED:
        telemetry.feedback(req.rating)
    return {"status": "recorded"}


def _role(request: Request) -> str:
    return getattr(request.state, "role", "local")


def _finish(cid: str, owner: str, user_text: str, original: str, pending: dict, result: dict,
            started: float, request: Request) -> ChatResponse:
    """Persist clarification state, the assistant message and the audit record."""
    if result.get("classification") == "ambiguous":
        prior = pending.get("clarification_context", "")
        store.set_pending(cid, result.get("clarification_questions", []), original, result.get("query_spec"),
                          prior + ("\n" if prior else "") + user_text, owner_id=owner)
    assistant_message_id = store.append(cid, "assistant", result.get("answer", ""), result, owner_id=owner)
    _audit(cid, user_text, result, started, principal=owner)
    return _to_response(cid, result, assistant_message_id, request)


def _start_turn(conversation_id: Optional[str], user_text: str, request: Request, clarify: bool = False):
    owner = request.state.principal
    try:
        cid = store.get_or_create(conversation_id, owner)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    if clarify:
        pending = store.pop_pending(cid, owner)
        hist = store.history(cid, owner_id=owner)
    else:
        hist = store.history(cid, owner_id=owner)
        pending = store.pop_pending(cid, owner)
    if pending.get("questions") and _starts_new_topic(user_text):
        # "tell me a joke" or "hi" after a clarification is not an answer to it:
        # handle it on its own instead of merging it into the earlier question.
        pending = {}
    question = (_clarification_prompt(pending.get("original_question", ""), pending.get("questions", []),
                                      pending.get("clarification_context", ""), user_text)
                if pending.get("questions") else user_text)
    original = pending.get("original_question") or ("" if clarify and pending else user_text)
    store.append(cid, "user", user_text, owner_id=owner)
    return cid, owner, hist, pending, question, original


@app.post("/api/chat", response_model=ChatResponse)
def chat(req: ChatRequest, request: Request):
    started = time.perf_counter()
    provider = _provider(req.model)
    with question_slot():
        cid, owner, hist, pending, question, original = _start_turn(req.conversation_id, req.message, request)
        try:
            result = run_question(question, hist, request_id=request.state.request_id, role=_role(request),
                                  provider=provider, principal=owner)
        except Exception as e:
            log.exception("workflow failed")
            _audit(cid, req.message, {"error_code": "internal_error"}, started, str(e), principal=owner)
            raise _internal_error(request, "The workflow")
    return _finish(cid, owner, req.message, original, pending, result, started, request)


@app.post("/api/clarify", response_model=ChatResponse)
def clarify(req: ClarifyRequest, request: Request):
    started = time.perf_counter()
    provider = _provider(req.model)
    with question_slot():
        cid, owner, hist, pending, question, original = _start_turn(req.conversation_id, req.answers, request,
                                                                    clarify=True)
        try:
            result = run_question(question, hist, request_id=request.state.request_id, role=_role(request),
                                  provider=provider, principal=owner)
        except Exception as e:
            log.exception("clarify workflow failed")
            _audit(cid, req.answers, {"error_code": "internal_error"}, started, str(e), principal=owner)
            raise _internal_error(request, "The workflow")
    return _finish(cid, owner, req.answers, original, pending, result, started, request)


@app.get("/api/history/{cid}", response_model=ConversationHistory)
def get_history(cid: str, request: Request):
    try:
        messages = store.history(cid, owner_id=request.state.principal, allow_admin=request.state.role == "admin")
        return ConversationHistory(conversation_id=cid, messages=[_public_message(m) for m in messages])
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest, request: Request):
    started = time.perf_counter()
    request_id = request.state.request_id
    provider = await run_in_threadpool(_provider, req.model)
    slot = question_slot()
    slot.__enter__()  # raises 503 when the process is at its in-flight limit
    try:
        cid, owner, hist, pending, question, original = await run_in_threadpool(
            _start_turn, req.conversation_id, req.message, request)
    except BaseException:
        slot.__exit__(None, None, None)
        raise
    role = _role(request)

    async def event_stream() -> AsyncIterator[str]:
        def send(evt: str, data: dict) -> str:
            return f"event: {evt}\ndata: {json.dumps(data)}\n\n"

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def worker() -> None:
            try:
                def notice(kind: str, data: dict) -> None:
                    loop.call_soon_threadsafe(queue.put_nowait, (kind, data))

                for event in run_question_stream(question, hist, request_id=request_id, role=role, provider=provider,
                                                 principal=owner, on_event=notice):
                    loop.call_soon_threadsafe(queue.put_nowait, event)
            except Exception as exc:  # surfaced to the client as a sanitized error event
                loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))
            finally:
                slot.__exit__(None, None, None)
                loop.call_soon_threadsafe(queue.put_nowait, None)

        threading.Thread(target=worker, name=f"stream-{request_id}", daemon=True).start()
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                if await request.is_disconnected():
                    from .db import cancel_query
                    cancel_query(request_id)
                    log.info("client disconnected; cancelled request %s", request_id)
                    return
                continue
            if event is None:
                return
            kind, payload = event
            if kind in ("status", "step", "plan", "result", "wait", "thought"):
                yield send(kind, payload)
            elif kind == "sql":
                if get_settings().ALLOW_SQL_PREVIEW:
                    yield send("sql", payload)
            elif kind == "error":
                log.error("stream workflow failed", exc_info=payload)
                await run_in_threadpool(_audit, cid, req.message, {"error_code": "internal_error"}, started,
                                        str(payload), owner)
                yield send("error", {"message": f"The workflow failed due to an internal error (request id {request_id}).",
                                     "error_code": "internal_error", "request_id": request_id})
            elif kind == "final":
                resp = await run_in_threadpool(_finish, cid, owner, req.message, original, pending, payload, started, request)
                yield send("final", resp.model_dump())

    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"X-Request-ID": request_id, "Cache-Control": "no-cache"})

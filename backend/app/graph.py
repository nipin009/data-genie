"""LangGraph workflow: explicit routing, guardrails at every boundary, bounded repair.

Nodes:
  cache_lookup -> (execute | classify)
  classify -> (clarify | schema | assistant_info | offtrack | retrieve)
  retrieve -> generate -> validate -> (execute | repair x<=MAX_REPAIR_RETRIES -> validate | giveup)
  execute -> (END | repair | giveup)
With the answering loop on (AGENT_LOOP), investigate (app/agent.py) takes the place of generate:
  retrieve -> investigate -> (validate -> execute | clarify | offtrack | giveup)

Guarantees:
- SQL never runs until classification is in_scope (or a cached query passes
  re-validation) and the AST policy plus semantic checks pass.
- The executed SQL is the normalized SQL regenerated from the validated AST.
- Every refusal carries a stable error code; raw errors stay in logs/audit.
- Each node's time and every LLM call are recorded on the request trace.
"""
import re
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, TypedDict

import sqlglot.expressions as exp
from langgraph.graph import END, StateGraph

from . import cache
from .answer import grounded_answer
from .classifier import WRITE_REASON, Classification, _deterministic_intent_guard, classify, only_a_guess
from .config import get_settings
from .db import execute_readonly_sql, get_engine, sql_dialect
from .entity_resolution import bind_planned_filters, resolve_entities, unknown_filter_values
from .example_bank import examples_context, retrieve_examples, trusted_answer
from .guardrails.cardinality import Table, check_cardinality
from .guardrails.fanout import check_fanout
from .guardrails.scope import data_domains, is_grounded, schema_vocabulary
from .guardrails.errors import GuardrailError, public_message
from .guardrails.input_guard import sanitize_history
from .guardrails.output_guard import restricted_result_columns, suppress_small_cells
from .guardrails.policy import get_policy
from .llm import active_model_id, active_provider, generate_sql_with_llm, has_llm_runtime, repair_sql_with_llm, rewrite_followup, summarize_with_llm
from .logging_config import log, redact
from .metrics import find_metrics, metrics_context
from .query_planning import (StructuredQueryPlan, build_planned_query_spec, plan_question,
                             spec_is_complete)
from .query_planning import _governed_type as query_planning_type
from .query_spec import FilterSpec, QuerySpec, build_query_spec
from .semantic_layer import apply_to_snapshot, get_layer
from .schema_introspection import SchemaSnapshot, extract_schema, find_join_path, catalog_fingerprint
from .schema_retrieval import fit_schema_context, render_schema_context, retrieve_relevant_schema
from .semantic_validation import TOP_N_ERROR, validate_semantics
from .sql_validation import ValidationResult, validate_sql
from .trace import RequestTrace, current_trace, end_trace, start_trace, timed
from .visualization import choose_chart
from . import agent, presentation, schema_answers, table_changes, user_tables, value_index

# Errors that a model rewrite cannot fix: stop instead of repairing.
SERVICE_ERRORS = {"db_busy", "llm_busy", "llm_timeout", "llm_unavailable", "llm_quota_exhausted",
                  "deadline_exceeded", "cancelled"}
NON_REPAIRABLE = {"db_busy", "llm_busy", "llm_timeout", "llm_unavailable", "llm_quota_exhausted", "deadline_exceeded",
                  "cancelled", "sensitive_output"}
# A failing first candidate is replaced by a passing alternative only for these
# correctness failures. Never for a security refusal (sensitive columns, writes,
# other schemas): an alternative must not answer a narrower question in its place.
SWAPPABLE = {"unknown_column", "unknown_table", "join_not_fk", "semantic_requirement", "semantic_fanout",
             "parse_error", "empty_sql", "limit_invalid", "offset_invalid", "wildcard_projection",
             "function_not_allowed", "cast_not_allowed", "execution_error", "cost_exceeded"}
# Only these failure classes justify the (optional, costlier) escalation model.
ESCALATION_PREFIXES = ("semantic", "execution", "cost")

STAGES = {
    "cache_lookup": "checking_cache", "classify": "classifying", "retrieve": "planning",
    "generate": "generating", "investigate": "investigating", "validate": "validating", "repair": "repairing",
    "execute": "executing", "clarify": "clarification_needed", "schema": "answering",
    "assistant_info": "answering", "offtrack": "answering", "giveup": "answering",
    "unhandled": "answering", "no_data": "answering", "change_table": "answering",
}


class AgentState(TypedDict, total=False):
    coverage_note: str
    question: str
    history: List[Dict[str, Any]]
    request_id: str
    role: str
    classification: str
    class_reason: str
    missing: List[str]
    clarification_questions: List[str]
    plan: Dict[str, Any]
    query_spec: Dict[str, Any]
    schema_context: str
    selected_tables: List[str]
    sql: str
    validation_error: Optional[str]
    error_code: Optional[str]
    warnings: List[str]
    retry_count: int
    escalation_attempted: bool
    row_detail_capped: bool
    cache_key: Optional[str]
    cached: bool
    fatal: bool
    columns: List[str]
    rows: List[Dict[str, Any]]
    row_count: int
    truncated: bool
    chart: Dict[str, Any]
    answer: str
    done: bool
    unhandled_fallback: bool
    trusted_sql: str
    trusted_question: str
    compiled_sql: str
    governed_plan: Dict[str, Any]
    schema_plan: Dict[str, Any]
    table_change: Dict[str, Any]
    # Where the current SQL came from (verified | compiled | generated), other
    # candidates still to compare with it, and how the comparison came out.
    sql_source: str
    alternatives: List[Dict[str, Any]]
    consensus: Dict[str, Any]
    # The answering loop: what it found, the query it chose with its rows, and how it got there.
    investigated: bool
    review: Dict[str, Any]
    agent_result: Dict[str, Any]
    agent_answer: str
    agent_assumptions: List[str]
    investigation: List[Dict[str, Any]]
    value_hint: str
    reply: str  # the model's own words for a message that needs no query
    language: str  # what the person wrote in, when it is not English
    gap: str  # days the question reaches for that have not arrived in the data
    asked: str  # the person's own words, when ``question`` is their message completed from the conversation
    cached_answer: Dict[str, Any]
    # After execution: checks on the result, assumptions taken, overall confidence.
    checks: List[Dict[str, str]]
    assumptions: List[str]
    confidence: Dict[str, Any]


# ---- schema snapshot with TTL refresh ----
_schema_cache: Optional[SchemaSnapshot] = None
_schema_loaded_at = 0.0
_schema_fingerprint: Optional[str] = None


def _approved_tables() -> Optional[set]:
    from .semantic_layer import get_layer
    layer = get_layer()
    if layer.column_policy != "catalog":
        return None
    return {layer.physical(name) for name in layer.tables}


def _fingerprint(engine, snap: SchemaSnapshot) -> Optional[str]:
    base = catalog_fingerprint(engine, list(snap.tables))
    return f"{base}:{user_tables.fingerprint()}" if base else None


def get_schema_snapshot(engine=None) -> SchemaSnapshot:
    global _schema_cache, _schema_loaded_at, _schema_fingerprint
    settings = get_settings()
    prefix, ttl = settings.TABLE_PREFIX or "", settings.SCHEMA_CACHE_TTL_SECONDS
    stale = _schema_cache is not None and ttl > 0 and time.monotonic() - _schema_loaded_at > ttl
    if _schema_cache is not None and not stale:
        from .semantic_layer import get_layer
        # An edited semantic layer applies immediately, not at the next TTL.
        stale = not _schema_cache.version.endswith("-" + get_layer().digest)
    if _schema_cache is not None and stale and _schema_fingerprint:
        # Timer expired: re-reflect only if the catalog actually changed.
        from .semantic_layer import get_layer
        if (_schema_cache.version.endswith("-" + get_layer().digest)
                and _fingerprint(engine or get_engine(), _schema_cache) == _schema_fingerprint):
            _schema_loaded_at = time.monotonic()
            return _schema_cache
    if _schema_cache is None or stale:
        try:
            eng = engine or get_engine()
            snap = extract_schema(eng, table_prefix=prefix, only=_approved_tables(),
                                  max_tables=getattr(settings, "MAX_REFLECT_TABLES", 0))
        except Exception:
            if _schema_cache is None:
                raise
            log.exception("schema refresh failed; keeping the previous snapshot")
            _schema_loaded_at = time.monotonic()
            return _schema_cache
        # Scope the app to its own prefixed tables: the database may be shared
        # with other projects whose tables must never be queried.
        if prefix:
            snap.tables = {n: ti for n, ti in snap.tables.items() if n.startswith(prefix)}
            snap.join_edges = [e for e in snap.join_edges if e[0] in snap.tables and e[2] in snap.tables]
        # Only tables and columns approved in the semantic layer stay visible.
        snap = apply_to_snapshot(snap, strict=settings.SEMANTIC_STRICT)
        # Tables people created on the Data page join the dataset's.
        from .semantic_layer import get_layer
        user_tables.merge_into(snap, get_layer())
        if _schema_cache is not None and _schema_cache.version != snap.version:
            log.info("schema version changed %s -> %s; clearing caches", _schema_cache.version, snap.version)
            from .entity_resolution import clear_entity_cache
            clear_entity_cache()
            cache.clear_all_caches()
        _schema_cache, _schema_loaded_at = snap, time.monotonic()
        _schema_fingerprint = _fingerprint(eng, snap)
    return _schema_cache


def reset_schema_cache() -> None:
    global _schema_cache
    _schema_cache = None
    from .entity_resolution import clear_entity_cache
    clear_entity_cache()
    cache.clear_all_caches()


# ---- helpers ----
def _trace() -> Optional[RequestTrace]:
    return current_trace()


def _note(code: Optional[str]) -> None:
    trace = _trace()
    if trace is not None:
        trace.add_guardrail(code)


def _known_tables(snap: SchemaSnapshot) -> Dict[str, set]:
    return {t: set(info.column_names) for t, info in snap.tables.items()}


def _validate(sql: str, state: AgentState) -> ValidationResult:
    settings = get_settings()
    snap = get_schema_snapshot()
    return validate_sql(sql, _known_tables(snap), settings.MAX_ROWS, join_edges=snap.join_edges,
                        dialect=sql_dialect(), analytics_schema=settings.ANALYTICS_SCHEMA,
                        exempt_row_detail=state.get("role") == "admin", mode=settings.GUARDRAIL_MODE)


def _spec_from_state(raw_spec: Optional[Dict[str, Any]]) -> Optional[QuerySpec]:
    if not raw_spec:
        return None
    spec = QuerySpec(**raw_spec)
    # LangGraph serializes filters to dictionaries; rebuild them.
    spec.filters = [x if isinstance(x, FilterSpec) else FilterSpec(**x) for x in raw_spec.get("filters", [])]
    return spec


def _history_lines(state: AgentState) -> List[str]:
    settings = get_settings()
    return sanitize_history(state.get("history"), settings.HISTORY_MAX_TURNS, settings.HISTORY_MAX_CHARS)


def _example_overlap(question: str) -> int:
    tokens = set(re.findall(r"[a-z0-9]+", question.lower()))
    found = retrieve_examples(question, limit=1)
    return sum(tag in tokens for tag in found[0].tags) if found else 0


def _with_notes(context: str) -> str:
    """The layer's dataset notes first: they are the same for every question, so prompts
    built on this context share a prefix the provider can cache."""
    notes = get_layer().prompt_notes()
    return f"DATASET NOTES:\n{notes}\n\n{context}" if notes else context


def _about_created_tables(question: str, history: Optional[List[Dict[str, Any]]]) -> bool:
    """The question, or the answer it follows up on, concerns a table someone created."""
    if user_tables.names_created_table(question):
        return True
    last = next((t for t in reversed(list(history or [])) if t.get("role") == "assistant"), {})
    used = (last.get("metadata") or {}).get("selected_tables") or []
    return any(user_tables.described(t) for t in used)


def _capable_model() -> bool:
    """A model strong enough to judge what a message means and to investigate (AGENT_LOOP)."""
    mode = get_settings().AGENT_LOOP
    return not (mode == "off" or (mode == "auto" and active_provider() != "gemini") or not has_llm_runtime())


def _use_agent(question: str, history: Optional[List[Dict[str, Any]]]) -> bool:
    """Whether the answering loop handles this question (rows of created tables are never sent to the model)."""
    return _capable_model() and not _about_created_tables(question, history)


def _whole_schema(question: str, snap) -> str:
    """Every dataset table, or the ones keyword search finds when the whole schema is too large to send."""
    names = [t for t in snap.tables if not user_tables.described(t)]
    whole = {"tables": {t: snap.tables[t] for t in names}, "selected": names,
             "edges": [e for e in snap.join_edges if e[0] in names and e[2] in names]}
    text = render_schema_context(whole)
    limit = get_settings().AGENT_SCHEMA_CHARS
    if limit <= 0 or len(text) <= limit:
        return _with_notes(text)
    found = retrieve_relevant_schema(question, snap, top_k=8)
    return _with_notes(fit_schema_context(found, "", question, set(), limit))


def _previous_model_plan(history: Optional[List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """The last compiled governed plan in this conversation, with the question it answered."""
    turns = list(history or [])
    for i in range(len(turns) - 1, -1, -1):
        meta = turns[i].get("metadata") or {}
        if turns[i].get("role") == "assistant" and meta.get("governed_plan"):
            asked = next((t.get("content", "") for t in reversed(turns[:i]) if t.get("role") == "user"), "")
            return {"question": asked, "plan": meta["governed_plan"]}
    return None


def _model_context(layer) -> str:
    from .semantic_model import describe

    def enum_values(table: str, column: str) -> List[str]:
        spec = layer.table(table)
        if spec is None:
            return []
        return list(spec.enums.get(column) or spec.value_synonyms.get(column, {}).keys())
    today = f"Today, for this data, is {layer.time.as_of}.\n" if layer.time.as_of else ""
    if layer.time.live:
        from .timeutil import today as business_today
        today = f"Today is {business_today().isoformat()}.\n"
    return today + describe(layer.model, enum_values)


def _compile_governed(layer, model_plan, question: str, resolution, previous, spec, snap) -> Dict[str, Any]:
    """Compiled SQL for a governed plan, or nothing (generation then writes the SQL).

    Filter values must be backed by the conversation; text filters are added
    to the spec so validation proves them in the SQL and an unknown value
    ("Bookz") is caught before running, as for generated SQL.
    """
    from .query_spec import FilterSpec
    from .semantic_model import NotCompilable, compile_plan, complete_ranking, ungrounded
    if not model_plan.compilable:
        log.info("governed plan: not expressible, generating SQL")
        return {}
    reason = ungrounded(layer.model, model_plan, question, [f.value for f in resolution.filters],
                        (previous or {}).get("plan")) or complete_ranking(model_plan, question)
    if reason:
        log.info("governed plan rejected: %s", reason)
        _note("plan_ungrounded")
        return {}
    required = [(layer.logical(f.table), f.column, str(f.value)) for f in resolution.filters]
    try:
        compiled = compile_plan(layer.model, model_plan, layer.physical, required)
    except NotCompilable as exc:
        log.info("governed plan not compiled: %s", exc)
        return {}
    known = {(f.table, f.column, str(f.value)) for f in spec.filters}
    for table, column, values in compiled.bound:
        dim_type = next((d.type for d in layer.model.dimensions.values()
                         if d.table == table and d.columns == (column,)), "text")
        if dim_type != "text":
            continue
        for value in values:
            item = FilterSpec(f"{layer.physical(table)}.{column}", "equals", value, table=layer.physical(table),
                              column=column, source="structured_plan")
            if (item.table, item.column, str(item.value)) not in known:
                spec.filters.append(item)
                known.add((item.table, item.column, str(item.value)))
    log.info("governed plan compiled: %s", model_plan.model_dump())
    return {"compiled_sql": compiled.sql, "governed_plan": model_plan.model_dump(), "query_spec": spec.as_dict()}


def _db_error(exc: Exception) -> Tuple[str, str]:
    """Map a database exception to (code, short hint) without SQL or bind data."""
    message = str(getattr(exc, "orig", None) or exc)
    message = message.split("[SQL:", 1)[0].strip().splitlines()[0] if message.strip() else type(exc).__name__
    low = message.lower()
    if "due to user request" in low:
        return "cancelled", "The query was cancelled."
    if "statement timeout" in low:
        return "cost_exceeded", "The query exceeded the time limit; add filters or pre-aggregate."
    return "execution_error", message[:300]


def _with_outer_limit(tree: exp.Expression, n: int, dialect: str) -> str:
    tree = tree.copy()
    tree.set("limit", exp.Limit(expression=exp.Literal.number(n)))
    return tree.sql(dialect=dialect, comments=False)


def _order_by_names(tree: exp.Expression, known: Dict[str, set], dialect: str) -> Optional[str]:
    """``SELECT a - b AS change ... ORDER BY ABS(change)`` with the name written out, or None if nothing changed.

    PostgreSQL accepts an output name in ORDER BY only on its own, not inside an expression; models often
    write it there. A name that is also a table column keeps meaning the column.
    """
    columns = {c for names in known.values() for c in names}
    tree, changed = tree.copy(), False
    for select in tree.find_all(exp.Select):
        named = {p.alias.lower(): p.this for p in select.expressions if isinstance(p, exp.Alias)}
        for item in (select.args["order"].expressions if select.args.get("order") else []):
            inside = item.this if isinstance(item, exp.Ordered) else item
            if isinstance(inside, exp.Column):
                continue
            for column in list(inside.find_all(exp.Column)):
                name = column.name.lower()
                if not column.table and name in named and name not in columns:
                    column.replace(exp.Paren(this=named[name].copy()))
                    changed = True
    return tree.sql(dialect=dialect, comments=False) if changed else None


_CALL_NAMES = {exp.Sum: "total", exp.Avg: "average", exp.Max: "highest", exp.Min: "lowest", exp.Count: "number_of"}


def _name_outputs(tree: exp.Expression, dialect: str) -> Optional[str]:
    """``SELECT SUM(quantity)`` -> ``... AS total_quantity``: a column called "sum" tells the reader nothing."""
    if not isinstance(tree, exp.Select):
        return None
    tree = tree.copy()
    taken, changed, items = {p.alias_or_name.lower() for p in tree.expressions}, False, []
    for item in tree.expressions:
        word = _CALL_NAMES.get(type(item))
        inner = {c.name.lower() for c in item.find_all(exp.Column)} if word else set()
        name = "row_count" if word == "number_of" and not inner else f"{word}_{inner.pop()}" if len(inner) == 1 else ""
        if name and name not in taken:
            taken.add(name)
            item, changed = exp.alias_(item.copy(), name), True
        items.append(item)
    if not changed:
        return None
    tree.set("expressions", items)
    return tree.sql(dialect=dialect, comments=False)


# ---- nodes ----
def node_cache_lookup(state: AgentState) -> AgentState:
    """Serve a previously validated query for an identical request; re-validate it first."""
    settings = get_settings()
    if settings.SQL_CACHE_SIZE <= 0:
        return {"cached": False}
    snap = get_schema_snapshot()
    key = cache.sql_cache_key(state["question"], _history_lines(state), snap.version, get_policy().version,
                              settings.DATABASE_URL, active_model_id(), state.get("role", "local"))
    entry = cache.sql_cache.get(key)
    if not entry:
        return {"cache_key": key, "cached": False}
    res = _validate(entry["sql"], state)
    if not res.ok:
        cache.sql_cache.delete(key)
        return {"cache_key": key, "cached": False}
    trace = _trace()
    if trace is not None:
        trace.cache_hit = True
    return {"cache_key": key, "cached": True, "sql": res.fixed_sql, "query_spec": entry["query_spec"],
            "selected_tables": entry["selected_tables"], "classification": "in_scope",
            "class_reason": entry.get("class_reason", "Served from validated query cache."),
            "validation_error": None, "error_code": None, "row_detail_capped": res.row_detail_capped,
            "warnings": list(res.warnings), "governed_plan": entry.get("governed_plan"),
            "cached_answer": entry.get("answer") or {}}


def _table_change(question: str, state: AgentState, snap, guard=None, asked_for: bool = False,
                  maybe: bool = False) -> Optional[AgentState]:
    """A proposal, question or outcome for a request to change the user's own tables; None for anything else."""
    if guard is not None and guard.code in ("prompt_injection", "raw_sql_input") or not generation_enabled()[0]:
        return None
    trace = _trace()
    try:
        out = table_changes.respond(question, state.get("history"), snap,
                                    trace.principal if trace else "local", state.get("role") or "local",
                                    asked_for=asked_for or (guard is not None and guard.reason == WRITE_REASON), maybe=maybe)
    except GuardrailError as e:
        _note(e.code)
        return {"classification": "unavailable", "class_reason": e.user_message, "missing": [],
                "clarification_questions": [], "error_code": e.code}
    except Exception:
        log.exception("table change could not be prepared")
        out = table_changes._reply("I couldn't work out that change, and nothing was changed. Please say which table, "
                                   "and what to add, change or delete.", "need_info")
    if out is not None:
        log.info("classify %s -> %s (table change %s)", redact(question, 80), out["classification"],
                 (out.get("table_change") or {}).get("status", "refused"))
        out.update(missing=[], clarification_questions=[])
    return out


def node_table_change(state: AgentState) -> AgentState:
    """The answer is ready: nothing here writes. An approved change was applied by ``table_changes.decide``."""
    return {"done": True, "columns": [], "rows": [], "row_count": 0,
            "chart": {"type": "none", "reason": "table change"}}


def node_classify(state: AgentState) -> AgentState:
    snap = get_schema_snapshot()
    settings = get_settings()
    question = state["question"]
    guard = _deterministic_intent_guard(question)
    # Words such as "drop", "key" or "table" only suggest what is meant: a capable model decides that itself.
    model_decides = _capable_model() and generation_enabled()[0]
    earlier_answer = any((t.get("metadata") or {}).get("sql") for t in (state.get("history") or [])[-1:])
    guess = guard if guard is not None and model_decides and only_a_guess(guard) else None
    if guess is not None and guess.label == "unsupported":
        guard = None
    earlier = schema_answers.previous_turn(state.get("history"), snap)
    # Words like "table" and "name" also open requests ("make me a table called friends"): unless every word
    # is understood as a question about the structure, the model says which of the two it is.
    maybe = (guard is not None and guard.label == "schema_request" and bool(getattr(snap, "tables", None))
             and not schema_answers.read(question, snap, earlier)[1])
    change = _table_change(question, state, snap, guard, maybe=maybe and guess is None)
    if change is not None:
        return change
    if guess is not None and not (guess.label == "schema_request" and not earlier_answer
                                  and schema_answers.about_the_whole_database(question, snap)):
        guard = None
    if guard is not None and guess is not None:  # "list all tables": every word understood, no model needed
        return {"classification": guard.label, "class_reason": guard.reason, "missing": [], "clarification_questions": []}
    if schema_answers.continues(question, earlier, snap):
        # "all" after "number of columns in each": on its own it would look unrelated.
        log.info("classify %s -> schema_request (continues a structure question)", redact(question, 80))
        return {"classification": "schema_request", "class_reason": "Continues the previous question about the tables.",
                "missing": [], "clarification_questions": []}
    if guard is None and schema_answers.asks_about_structure(question, snap):
        return {"classification": "schema_request", "class_reason": "Request is for database schema metadata.",
                "missing": [], "clarification_questions": []}
    schema_context = None
    governed = None
    use_agent = _use_agent(question, state.get("history"))
    if (settings.LLM_MERGED_INTENT_PLAN or use_agent) and has_llm_runtime():
        if use_agent:
            schema_context = _whole_schema(question, snap)
        else:
            retrieved = retrieve_relevant_schema(question, snap)
            schema_context = _with_notes(fit_schema_context(retrieved, metrics_context(find_metrics(question), False),
                                                            question, set(), settings.MAX_SCHEMA_CONTEXT_CHARS))
        layer = get_layer()
        if layer.model is not None and not user_tables.asks_about_created(question):
            # One call classifies and returns the governed plan (saves the planning call).
            governed = {"model": layer.model, "context": _model_context(layer),
                        "previous": _previous_model_plan(state.get("history"))}
    try:
        c = classify(question, snap.table_names(), state.get("history"), schema_context=schema_context,
                     vocab=schema_vocabulary(snap), governed=governed, investigates=use_agent,
                     **({"model_decides": True} if model_decides else {}))
    except GuardrailError as e:
        _note(e.code)
        # A model outage or overload is not a verdict on the question: answer
        # "try again" (node_giveup), not "unsupported", so clients and the
        # golden set can tell an unavailable model from a refused request.
        label = "unavailable" if e.code in SERVICE_ERRORS else "unsupported"
        return {"classification": label, "class_reason": e.user_message, "missing": [],
                "clarification_questions": [], "error_code": e.code}
    if c.label == "table_change":
        change = _table_change(question, state, snap, asked_for=True)
        if change is not None:
            return change
        if use_agent and not table_changes.is_command(question):
            # Two readings disagree on whether anything should change. Reading the data is harmless.
            c = Classification("in_scope", "Read as a question about the data.", [], [], 0.6, standalone=c.standalone,
                               language=c.language)
        else:
            c = Classification("unsupported", WRITE_REASON, [], [], 0.9)
    if c.label in ("not_in_schema", "unsupported", "unrelated") and c.confidence < 0.95 and c.code in (None, "out_of_scope") \
            and user_tables.asks_about_created(question):
        # The model overlooked a table the user made; its name and column are in the live schema.
        c = Classification("in_scope", "Asks about a table you created (model label corrected).", [], [], 0.8)
    log.info("classify %s -> %s (%s)", redact(question, 80), c.label, c.reason)
    out: AgentState = {"classification": c.label, "class_reason": c.reason, "missing": c.missing,
                       "clarification_questions": c.questions, "reply": c.reply, "language": c.language}
    previous = None
    if use_agent:
        # The same call wrote the complete question, from the whole conversation.
        # A question in English without a conversation stays as asked: rewording it can only change its meaning.
        if (state.get("history") or c.language) and c.label == "in_scope" and 3 <= len(c.standalone) <= 500 and c.standalone != question:
            log.info("read with the conversation: %s -> %s", redact(question, 80), redact(c.standalone, 200))
            out["question"], out["asked"] = c.standalone, question
    elif c.label == "in_scope":
        previous = _followup_subject(question, state.get("history"), snap)
    if previous:
        # "what about 2024?" -> "total sales in 2024": downstream planning, date
        # resolution and SQL generation then work on a complete question.
        try:
            rewritten = rewrite_followup(previous, question)
        except GuardrailError as e:
            _note(e.code)
            rewritten = f"{previous.rstrip(' ?.')}, {question}"
        log.info("follow-up rewritten: %s -> %s", redact(question, 80), redact(rewritten, 160))
        _note("followup_rewritten")
        out["question"] = rewritten
    if c.code == "out_of_scope":
        pass  # recorded by node_offtrack; declining is not an error for the client
    elif c.code:
        _note(c.code)
        out["error_code"] = c.code
    if c.plan is not None:
        out["plan"] = c.plan.model_dump()
    return out


_FOLLOWUP_OPENER = re.compile(
    r"^\s*(?:(?:what|how)\s+about|and|now|also|same|instead|but|then|only|just|what\s+if)\b|\binstead\b", re.I)


def _followup_subject(question: str, history, snap) -> Optional[str]:
    """Previous user question when ``question`` is a short follow-up without its own subject."""
    vocab = schema_vocabulary(snap)
    if vocab is None or not history or len(question.split()) > 8:
        return None
    # "What about catalog sales?" names data of its own, yet only makes sense
    # as a change to the previous question; explicit follow-up openers count.
    if is_grounded(question, vocab) and not _FOLLOWUP_OPENER.search(question):
        return None
    looked = 0
    for turn in reversed(history):
        if turn.get("role") != "user":
            continue
        prev = str(turn.get("content", "")).strip()
        if prev and is_grounded(prev, vocab):
            return prev
        looked += 1
        if looked >= 3:  # chained follow-ups: "what about 2024?" then "and 2023?"
            break
    return None


def node_retrieve(state: AgentState) -> AgentState:
    settings = get_settings()
    snap = get_schema_snapshot()
    question = state["question"]
    metrics = find_metrics(question)
    retrieved = retrieve_relevant_schema(question, snap)
    schema_context = _with_notes(render_schema_context(retrieved, metrics_context(metrics, False)))
    # A plan from the merged intent call is reused; fully specified template
    # questions skip planning; otherwise ask the planner. Every path degrades
    # safely to deterministic parsing when no model is available.
    plan: Optional[StructuredQueryPlan] = None
    # A question that asks exactly what a verified example asks is answered with
    # that example's SQL: no planning or generation call, same validation.
    trusted = trusted_answer(question)
    from .semantic_layer import get_layer
    layer = get_layer()
    model = layer.model
    previous = _previous_model_plan(state.get("history")) if model is not None else None
    if state.get("plan"):
        # From the merged intent+plan call; with a governed model it carries the governed plan too.
        plan = (query_planning_type(model) if model is not None else StructuredQueryPlan).model_validate(state["plan"])
    elif trusted:
        log.info("planning skipped: verified example %r", trusted[0].question)
    elif _use_agent(question, state.get("history")):
        log.info("planning skipped: the answering loop plans for itself")
    elif model is None and spec_is_complete(build_query_spec(question)) and _example_overlap(question) >= 2:
        log.info("planning skipped: deterministic spec is complete")
    else:
        try:
            plan = plan_question(question, schema_context, model=model,
                                 model_context=_model_context(layer) if model is not None else "",
                                 previous=previous)
        except GuardrailError as e:
            _note(e.code)
    spec = build_planned_query_spec(question, plan)
    resolution = resolve_entities(question, snap, retrieved["selected"])
    bind_planned_filters(spec.filters, snap, retrieved["selected"], resolved=resolution.filters)
    # Value linking or filter binding can name a table that keyword retrieval
    # missed (for example a category value such as Books, or demographics).
    # Include that table and a bounded FK path so the SQL generator has every
    # required join available.
    for item in list(resolution.filters) + [f for f in spec.filters if f.source == "planned_field_binding"]:
        if item.table not in retrieved["selected"] and item.table in snap.tables:
            anchor = retrieved["selected"][0] if retrieved["selected"] else item.table
            for edge in find_join_path(snap, anchor, item.table, max_depth=5):
                for table_name in (edge[0], edge[2]):
                    if table_name not in retrieved["selected"]:
                        retrieved["selected"].append(table_name)
                        retrieved["tables"][table_name] = snap.tables[table_name]
            if item.table not in retrieved["selected"]:
                retrieved["selected"].append(item.table)
                retrieved["tables"][item.table] = snap.tables[item.table]
    existing = {(item.table, item.column, str(item.value)) for item in spec.filters}
    for item in resolution.filters:
        if (item.table, item.column, str(item.value)) not in existing:
            spec.filters.append(item)
    retrieved["edges"] = [e for e in snap.join_edges if e[0] in retrieved["selected"] and e[2] in retrieved["selected"]]
    keep = {(f.table, f.column) for f in spec.filters if f.table and f.column}
    schema_context = _with_notes(fit_schema_context(retrieved, metrics_context(metrics, False), question, keep,
                                                    settings.MAX_SCHEMA_CONTEXT_CHARS))
    ctx = schema_context + "\n" + resolution.render() + "\n" + examples_context(question) + "\n" + spec.render()
    out: AgentState = {"schema_context": ctx, "selected_tables": retrieved["selected"], "query_spec": spec.as_dict()}
    if trusted:
        out["trusted_sql"], out["trusted_question"] = trusted[1], trusted[0].question
    elif model is not None and getattr(plan, "model", None) is not None and not user_tables.names_created_table(question):
        # The governed measures only cover the dataset, never a table someone created.
        out.update(_compile_governed(layer, plan.model, question, resolution, previous, spec, snap))
    # The loop is told how far each table reaches and works out what that means for the question.
    gap = None if not trusted and _use_agent(question, state.get("history")) else _date_coverage_gap(spec)
    if gap:
        _note("date_out_of_range")
    else:
        unknown = unknown_filter_values(spec.filters, snap, question)
        if unknown:
            item, suggestions = unknown[0]
            label = item.column.replace("_", " ")
            table_label = item.table.removeprefix(settings.TABLE_PREFIX or "").replace("_", " ")
            gap = (f"I couldn't find a {label} called \"{item.value}\" in the {table_label} data, so I didn't run "
                   f"a query that would just return 0. Did you mean one of: {', '.join(suggestions)}? "
                   f"If you didn't mean to filter by {label}, ask again without it.")
            _note("unknown_value")
            if not trusted and _use_agent(question, state.get("history")):
                # The loop can look the word up itself: it may be stored under another name or in another column.
                out["value_hint"], gap = f"'{item.value}' is not a {label} in {item.table}.", None
    if gap:
        out["coverage_note"] = gap
    return out


_COVERAGE_TTL = 300.0
_coverage_cache: Dict[Tuple[str, str], Tuple[float, Any, Any]] = {}


def _column_range(table: str, column: str) -> Tuple[Any, Any]:
    """MIN/MAX of a reflected date column, cached briefly (read-only, identifiers from reflection)."""
    key = (table, column)
    now = time.monotonic()
    hit = _coverage_cache.get(key)
    if hit and hit[0] > now:
        return hit[1], hit[2]
    snap = get_schema_snapshot()
    info = snap.tables.get(table)
    if info is None or column not in {c.name for c in info.columns}:
        return None, None
    from sqlalchemy import text as _sql_text
    from .db import readonly_session
    with readonly_session() as conn:
        row = conn.execute(_sql_text(f'SELECT MIN("{column}"), MAX("{column}") FROM "{table}"')).first()
    lo, hi = (row[0], row[1]) if row else (None, None)
    _coverage_cache[key] = (now + _COVERAGE_TTL, lo, hi)
    return lo, hi


def _as_date(value: Any):
    from datetime import date, datetime
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.fromisoformat(str(value)[:10]).date()
    except (TypeError, ValueError):
        return None


def _date_coverage_gap(spec) -> Optional[str]:
    """Explain, instead of querying, when a resolved date range has no data at all."""
    from datetime import timedelta
    for f in getattr(spec, "filters", []) or []:
        resolved = _resolved_range(f)
        if resolved is None:
            continue
        table, column, start, end = resolved
        if not start or not end:
            continue
        try:
            lo, hi = _column_range(table, column)
        except Exception:
            log.warning("date coverage check failed for %s.%s", table, column)
            return None
        lo, hi = _as_date(lo), _as_date(hi)
        if not lo or not hi:
            continue
        if start > hi or end <= lo:
            label = table.removeprefix(get_settings().TABLE_PREFIX or "").replace("_", " ")
            last_day = end - timedelta(days=1)
            return (f"There is no {label} data for {start.isoformat()} to {last_day.isoformat()}, so I didn't run a "
                    f"query that would only return nothing. The {label} data covers {lo.isoformat()} to "
                    f"{hi.isoformat()}. Try a period inside that range, for example a specific month or year.")
    return None


def _resolved_range(f) -> Optional[Tuple[str, str, Any, Any]]:
    """(table, column, start, end_exclusive) for date filters resolved by code, else None.

    Only deterministic filters are used (calendar phrases parsed on the server);
    model-planned dates are never trusted for this check.
    """
    from datetime import date, timedelta
    from .semantic_layer import get_layer
    from .timeutil import today as business_today
    today = business_today()
    if f.source == "date_resolver" and f.operator == "between" and f.table and f.column:
        return f.table, f.column, _as_date(f.value), _as_date(f.end_value)
    target = get_layer().default_time()
    if f.source != "heuristic" or not target or f.field != target[1]:
        return None
    table = target[0]
    try:
        n = int(f.value)
    except (TypeError, ValueError):
        return None
    if f.operator == "last_days":
        return table, target[1], today - timedelta(days=n), today + timedelta(days=1)
    if f.operator == "last_months":
        month = today.month - n
        year = today.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        return table, target[1], today.replace(year=year, month=month, day=1), today + timedelta(days=1)
    if f.operator == "year":
        return table, target[1], date(n, 1, 1), date(n + 1, 1, 1)
    return None


def node_no_data(state: AgentState) -> AgentState:
    return {"answer": state.get("coverage_note", ""), "done": True, "sql": None, "columns": [], "rows": [],
            "row_count": 0, "chart": {"type": "none", "reason": "requested period has no data"}}


def route_after_retrieve(state: AgentState) -> str:
    if state.get("coverage_note"):
        return "no_data"
    if not state.get("trusted_sql") and _use_agent(state["question"], state.get("history")):
        return "investigate"
    return "generate"


def _newest_dates() -> Dict[str, Any]:
    """Physical event table -> the last day it has rows for."""
    model, out = get_layer().model, {}
    for fact in (model.facts.values() if model is not None else ()):
        role = fact.roles.get("date")
        if role is None:
            continue
        table = get_layer().physical(fact.table)
        try:
            newest = _as_date(_column_range(table, role.column)[1])
        except Exception as exc:  # a hint must never cost the answer
            log.warning("newest date of %s unknown: %s", table, type(exc).__name__)
            continue
        if newest:
            out[table] = newest
    return out


def _not_there_yet(sql: str) -> str:
    """A live dataset arrives with a delay: a query that reaches past the newest rows finds gaps, not zeros."""
    from datetime import date
    from .consensus import read_sql
    from .timeutil import today as business_today
    if not get_layer().time.live:
        return ""
    today = business_today()
    asked = [d for d in (_as_date(x) for x in re.findall(r"\d{4}-\d{2}-\d{2}", sql)) if isinstance(d, date)]
    if re.search(r"\bCURRENT_(?:DATE|TIMESTAMP)\b|\bNOW\(", sql, re.I):
        asked.append(today)
    reading = read_sql(sql, sql_dialect())
    tables = {t.lower() for t in (reading.tables if reading else ())}
    late = {t: d for t, d in _newest_dates().items() if t.lower() in tables and any(d < a <= today for a in asked)}
    if not late:
        return ""
    prefix = get_settings().TABLE_PREFIX or ""
    return " ".join(f"The {t.removeprefix(prefix).replace('_', ' ')} data reaches {d.isoformat()} so far; later days "
                    f"have not arrived yet." for t, d in sorted(late.items()))


def _agent_hints(state: AgentState, snap) -> str:
    """Facts found by code for this question: today's date, periods, values its words match, similar examples."""
    from .timeutil import today as business_today
    layer = get_layer()
    lines = [f"Today is {business_today().isoformat()}." if layer.time.live
             else f"Today, for this data, is {layer.time.as_of or business_today().isoformat()}."]
    newest = _newest_dates() if layer.time.live else {}
    if newest:
        lines.append("Newest rows (nothing later has arrived, so a count for later days is unknown, not 0): "
                     + ", ".join(f"{t} {d.isoformat()}" for t, d in newest.items()) + ".")
    spec = _spec_from_state(state.get("query_spec"))
    for f in spec.filters if spec else []:
        period = _resolved_range(f)
        if period and period[2] and period[3]:
            lines.append(f"The period in the question is {period[2].isoformat()} up to, not including, "
                         f"{period[3].isoformat()}.")
            break
    if state.get("value_hint"):
        lines.append(state["value_hint"])
    if state.get("asked"):
        from .llm import delimited
        lines.append("The question was completed from the conversation. The person's own words, which win if the two "
                     f"differ:\n{delimited('message', state['asked'])}")
    if state.get("language"):
        lines.append(f"The person wrote in {state['language']}: write note, answer, question and options in {state['language']}.")
    if str(state.get("class_reason", "")).startswith("To be checked"):
        lines.append(f"A first reading was not sure about this message. {state['class_reason']}. Decide yourself: ask_user when "
                     "it could be about several quite different things and neither its words nor the conversation say which.")
    values = value_index.for_question(state["question"], snap)
    if values:
        lines.append(f"Words of the question that occur in the data (they may or may not be what is meant):\n"
                     f"<values>\n{values}\n</values>")
    formulas = metrics_context(find_metrics(state["question"]), False)
    return "\n".join(x for x in lines + [formulas, examples_context(state["question"])] if x)


def _agent_history(state: AgentState) -> str:
    """Earlier questions and queries, with a question the assistant asked last (the reply may answer it)."""
    settings = get_settings()
    lines = sanitize_history(state.get("history"), settings.HISTORY_MAX_TURNS, settings.HISTORY_MAX_CHARS, results=True)
    last = next((t for t in reversed(state.get("history") or []) if t.get("role") == "assistant"), {})
    asked = (last.get("metadata") or {}).get("clarification_questions") or []
    if asked:
        lines.append(f"assistant asked: {' '.join(str(q) for q in asked)[:400]}")
    return "\n".join(lines) or "(none)"


def node_investigate(state: AgentState) -> AgentState:
    """Let the model look, try, check and answer (app/agent.py); every query passes the usual guardrails."""
    from .consensus import read_sql
    snap = get_schema_snapshot()
    free = {**state, "investigated": True}

    def run(sql: str, number: int) -> agent.Tried:
        checked = _check(sql, free)
        if checked.get("validation_error"):
            return agent.Tried(number, sql, code=checked["error_code"], error=checked["validation_error"])
        tried = agent.Tried(number, checked["sql"], warnings=list(checked.get("warnings") or []),
                            advice=checked.get("advice") or "")
        result, error = _run_sql(checked["sql"], free)
        if error:
            tried.code, tried.error = error["error_code"], error["validation_error"]
            return tried
        restricted = restricted_result_columns(result["columns"])
        if restricted:
            tried.code, tried.error = "sensitive_output", f"Restricted columns: {', '.join(restricted)}"
            return tried
        rows, _ = suppress_small_cells(result["columns"], list(result["rows"]),
                                       get_policy().limit("small_cell_min_count", 0))
        tried.result = {**result, "rows": rows}
        try:
            tried.gap = _not_there_yet(tried.sql)
            import sqlglot
            tried.notes = value_index.filter_notes(sqlglot.parse_one(tried.sql, read=sql_dialect()), snap)
        except Exception as exc:  # a hint must never cost the query
            log.warning("filter notes failed: %s", type(exc).__name__)
        return tried

    draft = state.get("compiled_sql") or ""
    try:
        found = agent.investigate(state["question"], _whole_schema(state["question"], snap), run,
                                  lambda word: value_index.describe(word, snap), history=_agent_history(state),
                                  draft_sql=draft, hints=_agent_hints(state, snap),
                                  dialect="SQLite" if sql_dialect() == "sqlite" else "PostgreSQL")
    except GuardrailError as e:
        _note(e.code)
        return {"sql": "", "validation_error": e.detail, "error_code": e.code, "fatal": True}
    base: AgentState = {"investigated": True, "investigation": found.steps, "retry_count": 0, "alternatives": []}
    if found.kind == "ask":
        options = [f"Options: {'; '.join(found.options)}"] if found.options else []
        return {**base, "classification": "ambiguous", "sql": "",
                "class_reason": "The question can be read in ways that give different answers.",
                "clarification_questions": [" ".join([found.question] + options)]}
    if found.kind == "not_in_data":
        return {**base, "classification": "not_in_schema", "sql": "",
                "class_reason": found.detail or "The tables hold nothing that measures this."}
    if found.kind == "failed" or found.query is None:
        _note(found.code or "empty_sql")
        return {**base, "sql": "", "validation_error": found.detail, "error_code": found.code or "empty_sql",
                "fatal": True}
    query = found.query
    compiled = query.source == "compiled"
    reading = read_sql(query.sql, sql_dialect())
    return {**base, "sql": query.sql, "sql_source": "compiled" if compiled else "generated",
            "warnings": query.warnings, "agent_result": {"sql": query.sql, "result": query.result},
            "agent_answer": found.answer, "agent_assumptions": found.assumptions + list(dict.fromkeys(t.gap for t in found.tried if t.gap)),
            "gap": " ".join(dict.fromkeys(t.gap for t in found.tried if t.gap)),
            "review": {"confirmed": found.confirmed, "cut_short": found.cut_short, "queries": len(found.tried)},
            # The plan describes the draft only: another query is described by its own result.
            "query_spec": state.get("query_spec") if compiled else {},
            "governed_plan": state.get("governed_plan") if compiled else None,
            "selected_tables": sorted(reading.tables) if reading and reading.tables else state.get("selected_tables")}


def route_after_investigate(state: AgentState) -> str:
    if state.get("fatal"):
        return "giveup"
    return {"ambiguous": "clarify", "not_in_schema": "offtrack"}.get(state.get("classification") or "", "validate")


def node_schema_answer(state: AgentState) -> AgentState:
    """Answer a question about the database's structure from the live schema; no SQL is written or run."""
    out = schema_answers.answer(state["question"], state.get("history"), get_schema_snapshot(),
                                use_model=has_llm_runtime() and generation_enabled()[0])
    return {"answer": out["answer"], "done": True, "columns": [], "rows": [], "row_count": 0,
            "selected_tables": out["tables"], "schema_plan": out["plan"],
            "chart": {"type": "none", "reason": "schema metadata request"}}


def _domain_text() -> Tuple[str, str, str, List[str]]:
    """(assistant name, subject, summary, example questions) from the semantic layer."""
    from .semantic_layer import get_layer
    d = get_layer().domain
    examples = list(d.example_questions)
    return d.name, d.subject, d.summary, examples


def _examples_sentence(examples: List[str]) -> str:
    if not examples:
        return ""
    return "For example: " + ", ".join(f"\"{e}\"" for e in examples[:3]) + "."


def node_assistant_info(state: AgentState) -> AgentState:
    """Answer product/help questions without treating them as database queries."""
    q = state["question"].lower()
    name, subject, summary, examples = _domain_text()
    about = f" ({summary})" if summary else ""
    if state.get("reply"):
        return {"answer": state["reply"], "done": True, "columns": [], "rows": [], "row_count": 0,
                "chart": {"type": "none", "reason": "Data Genie information request"}}
    try_these = _examples_sentence(examples)
    if re.search(r"\b(?:thanks?|thx|ty|cheers)\b", q):
        answer = "You're welcome! Ask another question about your data whenever you like."
    elif re.search(r"\bhow\s+(?:are\s+you|is\s+it\s+going|are\s+things)\b", q):
        answer = f"I'm doing well, thanks! I'm ready to dig into your data. {try_these}".strip()
    elif re.search(r"\b(?:bye|goodbye|see you)\b", q):
        answer = "Bye! Come back any time you want to explore your data."
    elif re.search(r"\b(?:hello+|hi+|hey+|hiya|yo|greetings|morning|afternoon|evening)\b", q):
        answer = f"Hi! I'm {name}. I can answer questions about your {subject}{about}. What would you like to explore?"
    elif any(x in q for x in ("how do you work", "how does this work", "how does this app work", "how to use", "how do i use")):
        answer = (f"Ask a plain-language question about your {subject}. {try_these} I clarify ambiguous requests, "
                  "generate a read-only query, validate it against the approved schema, and show results taken "
                  "only from the database.")
    elif any(x in q for x in ("security", "privacy", "safe", "personal data")):
        answer = (f"{name} runs read-only queries over approved tables and columns only, and restricts personal "
                  "and payment identifiers. It can provide aggregated analytics, but not contact details, card data "
                  "or other restricted fields.")
    else:
        answer = (f"I'm {name}. I can analyze your {subject}{about}, explain the available tables, and draw charts. "
                  f"{try_these}").strip()
    return {"answer": answer, "done": True, "columns": [], "rows": [], "row_count": 0,
            "chart": {"type": "none", "reason": "Data Genie information request"}}


def node_generate(state: AgentState) -> AgentState:
    if state.get("trusted_sql") and not state.get("retry_count"):
        log.info("using verified example SQL for %r", state.get("trusted_question"))
        return {"sql": state["trusted_sql"], "retry_count": 0, "escalation_attempted": False,
                "unhandled_fallback": False, "sql_source": "verified", "alternatives": []}
    if state.get("compiled_sql") and not state.get("retry_count"):
        log.info("using SQL compiled from the governed plan")
        return {"sql": state["compiled_sql"], "retry_count": 0, "escalation_attempted": False,
                "unhandled_fallback": False, "sql_source": "compiled",
                "alternatives": _alternatives(state, state["compiled_sql"])}
    extra = 0 if state.get("retry_count") or not has_llm_runtime() else max(0, get_settings().SQL_CANDIDATES - 1)
    try:
        if extra:
            # The first candidate and the independent ones are written at the same time.
            sql, alternatives = _generate_together(state, extra)
        else:
            sql, alternatives = generate_sql_with_llm(state["question"], state.get("schema_context", ""),
                                                      state.get("history")), []
    except GuardrailError as e:
        _note(e.code)
        return {"sql": "", "validation_error": e.detail, "error_code": e.code, "fatal": True,
                "retry_count": state.get("retry_count", 0), "unhandled_fallback": False}
    log.info("generated SQL: %s", redact(sql))
    return {"sql": sql, "retry_count": state.get("retry_count", 0), "sql_source": "generated",
            "alternatives": alternatives, "escalation_attempted": False, "unhandled_fallback": not bool(sql.strip())}


def _generate_together(state: AgentState, extra: int) -> Tuple[str, List[Dict[str, Any]]]:
    """The first candidate (variant 0) and ``extra`` independent ones, requested concurrently.

    A failure of the first raises (as a single generation would); a failed
    extra one is skipped.
    """
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    def write(variant: int) -> str:
        return generate_sql_with_llm(state["question"], state.get("schema_context", ""), state.get("history"),
                                     variant=variant)
    with ThreadPoolExecutor(max_workers=extra + 1) as pool:
        futures = [pool.submit(contextvars.copy_context().run, write, v) for v in range(extra + 1)]
        first = futures[0].result()
        others: List[Dict[str, Any]] = []
        seen = {" ".join(first.split()).lower()}
        for future in futures[1:]:
            try:
                sql = future.result()
            except GuardrailError as e:
                _note(f"candidate_skipped:{e.code}")
                continue
            key = " ".join((sql or "").split()).lower()
            if key and key not in seen:
                seen.add(key)
                others.append({"sql": sql, "source": "generated"})
                log.info("candidate SQL: %s", redact(sql))
    return first, (others if first.strip() else [])


def _alternatives(state: AgentState, primary_sql: str) -> List[Dict[str, Any]]:
    """Model-written queries to cross-check compiled SQL (SQL_CANDIDATES - 1 of them).

    A failed call costs the request nothing: the first candidate stands alone.
    """
    wanted = get_settings().SQL_CANDIDATES - 1
    if wanted <= 0 or not has_llm_runtime():
        return []
    seen = {" ".join(primary_sql.split()).lower()}
    out: List[Dict[str, Any]] = []
    for k in range(wanted):
        try:
            sql = generate_sql_with_llm(state["question"], state.get("schema_context", ""), state.get("history"),
                                        variant=k)
        except GuardrailError as e:
            _note(f"candidate_skipped:{e.code}")
            break
        key = " ".join((sql or "").split()).lower()
        if key and key not in seen:
            seen.add(key)
            out.append({"sql": sql, "source": "generated"})
            log.info("candidate SQL: %s", redact(sql))
    return out


def node_unhandled_fallback(state: AgentState) -> AgentState:
    return {
        "answer": (
            "This deployment is running in limited offline mode, so it cannot safely generate SQL "
            "for that request. I won't substitute a different calculation. Start Ollama with the configured "
            "local model for general Text-to-SQL, or try a supported demo metric such as revenue, "
            "order count, average order value, ratings, returns, payments, or a category/country/segment/brand breakdown."
        ),
        "done": True,
        "sql": None,
        "columns": [],
        "rows": [],
        "row_count": 0,
        "chart": {"type": "none", "reason": "general Text-to-SQL requires a configured local model"},
    }


def node_validate(state: AgentState) -> AgentState:
    out = _check(state.get("sql", ""), state)
    if (out.get("validation_error") and out.get("error_code") in SWAPPABLE and not state.get("retry_count")
            and state.get("alternatives")):
        # A failing first candidate is replaced by a passing alternative: no repair call.
        for i, alt in enumerate(state["alternatives"]):
            alt_out = _check(alt["sql"], state)
            if not alt_out.get("validation_error"):
                _note("candidate_swapped")
                log.info("first candidate failed (%s); using the %s alternative", out.get("error_code"),
                         alt["source"])
                return {**alt_out, "sql_source": alt["source"], "alternatives": state["alternatives"][i + 1:]}
    return out


def _check(sql: str, state: AgentState) -> AgentState:
    """Every check a candidate must pass before it runs; the fixed SQL when it passes."""
    res = _validate(sql, state)
    if not res.ok:
        _note(res.code)
        return {"validation_error": res.error, "error_code": res.code}
    sql = res.fixed_sql or sql
    if sql_dialect() == "postgres" and res.ast is not None:
        sql = _order_by_names(res.ast, _known_tables(get_schema_snapshot()), "postgres") or sql
    if res.ast is not None:
        import sqlglot
        sql = _name_outputs(sqlglot.parse_one(sql, read=sql_dialect()), sql_dialect()) or sql
    # The answering loop checks the result against the question itself; the requirements parsed from the wording
    # are guesses there, and would reject a query that found the right value under another name.
    spec = None if state.get("investigated") else _spec_from_state(state.get("query_spec"))
    if spec and res.row_detail_capped and spec.top_n and spec.top_n > (res.effective_limit or 0):
        spec.top_n = None  # the person-level cap intentionally overrides a larger Top-N
    semantic_error = validate_semantics(sql, spec, res.ast)
    if semantic_error and spec and spec.top_n and semantic_error == TOP_N_ERROR.format(n=spec.top_n) \
            and res.ast is not None and spec.top_n <= (res.effective_limit or spec.top_n):
        # Deterministic repair: the only gap is the requested Top-N bound.
        sql = _with_outer_limit(res.ast, spec.top_n, sql_dialect())
        _note("top_n_autofixed")
        semantic_error = validate_semantics(sql, spec)
    if semantic_error:
        _note("semantic_requirement")
        return {"validation_error": f"Semantic validation failed: {semantic_error}", "error_code": "semantic_requirement"}
    broken = [c for c in get_layer().checks if c.violated(state.get("question", ""), sql)]
    if broken:
        for c in broken:
            _note(f"layer_check:{c.name}")
        return {"validation_error": "Dataset rule not followed: " + " ".join(c.message for c in broken),
                "error_code": "semantic_requirement"}
    model = get_layer().model
    # Tables that only describe others (dates, boroughs, kinds): a condition on them picks rows, nobody counts them.
    describing = {get_layer().physical(r.table) for f in model.facts.values() for r in f.roles.values()} - {
        get_layer().physical(f.table) for f in model.facts.values()} if model is not None else set()
    fanout = check_fanout(res.ast, get_schema_snapshot().join_edges, describing)
    if fanout:
        _note("fanout_aggregate")
        return {"validation_error": f"Semantic validation failed: {fanout}", "error_code": "semantic_fanout"}
    repeats = _repeated_rows(res.ast)
    if repeats is not None and repeats.inflated:
        _note("fanout_aggregate")
        return {"validation_error": f"Semantic validation failed: {repeats.message}", "error_code": "semantic_fanout"}
    warnings = list(res.warnings)
    for warning in warnings:
        _note(f"report:{warning}")
    if res.row_detail_capped:
        warnings.append("row_detail_capped")
    return {"validation_error": None, "error_code": None, "sql": sql,
            "row_detail_capped": res.row_detail_capped, "warnings": warnings,
            "advice": repeats.message if repeats is not None else ""}


def _repeated_rows(tree: Optional[exp.Expression]):
    """Joins that count rows more than once; the database settles what the declared keys do not."""
    def is_unique(probe: str) -> Optional[bool]:
        try:
            return not execute_readonly_sql(probe, max_rows=1, check_plan=True)["rows"]
        except Exception as exc:  # unknown is not a reason to reject
            log.info("join check could not ask the database: %s", type(exc).__name__)
            return None
    try:
        tables = {name.lower(): Table({c.lower() for c in info.column_names}, tuple(k.lower() for k in info.primary_keys))
                  for name, info in get_schema_snapshot().tables.items()}
        return check_cardinality(tree, tables, is_unique, sql_dialect())
    except Exception as exc:
        log.warning("join check failed: %s", type(exc).__name__)
        return None


def _run_sql(sql: str, state: AgentState, optional: bool = False
             ) -> Tuple[Optional[Dict[str, Any]], Optional[AgentState]]:
    """(result, None) or (None, error state). Results are cached by SQL.

    An ``optional`` query (a cross-check) runs only if a query slot is free now.
    """
    settings = get_settings()
    snap = get_schema_snapshot()
    scope = ""
    if getattr(settings, "RESULT_CACHE_PER_PRINCIPAL", False):
        trace = current_trace()
        scope = f"{getattr(trace, 'principal', '')}|{getattr(trace, 'role', '')}"
    key = (cache.result_cache_key(sql, snap.version, settings.DATABASE_URL, scope)
           if settings.RESULT_CACHE_SIZE > 0 else None)
    out = cache.result_cache.get(key) if key else None
    if out is not None:
        _note("result_cache_hit")
        return out, None
    try:
        out = execute_readonly_sql(sql, request_id=state.get("request_id"), check_plan=True,
                                   wait_for_slot=not optional)
    except GuardrailError as e:
        _note(e.code if not optional else f"candidate_skipped:{e.code}")
        return None, {"validation_error": e.detail, "error_code": e.code, "done": False}
    except Exception as e:
        code, hint = _db_error(e)
        log.warning("execution failed (%s): %s", code, e)
        _note(code)
        return None, {"validation_error": f"Execution error: {hint}", "error_code": code, "done": False}
    if key:
        cache.result_cache.set(key, out)
    return out, None


def _run_candidates(state: AgentState) -> Tuple[Dict[str, Any], List[Any], Optional[AgentState]]:
    """Run the current SQL and its validated alternatives side by side and pick a result.

    Returns (state updates, the candidates, error state when nothing ran).
    """
    import contextvars
    from concurrent.futures import ThreadPoolExecutor
    from .consensus import Candidate, describe_difference, select

    first = Candidate(state["sql"], state.get("sql_source") or "generated", warnings=list(state.get("warnings") or []))
    candidates = [first]
    known = state.get("agent_result") or {}
    if known.get("sql") == first.sql and not state.get("retry_count"):
        first.result = known["result"]  # the loop ran it a moment ago
        return {}, candidates, None
    for alt in ([] if state.get("cached") or state.get("retry_count") else state.get("alternatives") or []):
        checked = _check(alt["sql"], state)
        if checked.get("validation_error"):
            log.info("alternative candidate rejected: %s", checked.get("error_code"))
            continue
        candidates.append(Candidate(checked["sql"], alt["source"], warnings=list(checked.get("warnings") or [])))
    if len(candidates) == 1:
        out, error = _run_sql(first.sql, state)
        first.result = out
        return {}, candidates, error
    with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
        futures = [pool.submit(contextvars.copy_context().run, _run_sql, c.sql, state, i > 0)
                   for i, c in enumerate(candidates)]
        outcomes = [f.result() for f in futures]
    for c, (out, error) in zip(candidates, outcomes):
        c.result = out
        if error:
            c.error, c.error_code = error.get("validation_error"), error.get("error_code")
    if not any(c.ran for c in candidates):
        return {}, candidates, outcomes[0][1]
    if not first.ran and first.error_code not in SWAPPABLE:
        return {}, candidates, outcomes[0][1]  # e.g. a refusal: never answered by another candidate
    sel = select(candidates)
    chosen = candidates[sel.chosen]
    ran = [c for c in candidates if c.ran]
    consensus: Dict[str, Any] = {"candidates": len(ran), "agree": sel.agree, "chosen": chosen.source,
                                 "alternative": None}
    if sel.agree is False:
        winners = next(g for g in sel.groups if sel.chosen in g)
        other = candidates[next(i for g in sel.groups if g is not winners for i in g)]
        layer = get_layer()
        facts = ({layer.physical(f.table) for f in layer.model.facts.values()} if layer.model is not None else ())
        consensus["alternative"] = {"source": other.source, "row_count": len(other.result.get("rows") or []),
                                    "reading": describe_difference(chosen.sql, other.sql, facts, sql_dialect()),
                                    "sql": other.sql}
        _note("candidates_disagree")
        log.info("candidates disagree; answering with the %s one. Other reading: %s", chosen.source,
                 consensus["alternative"]["reading"] or "(no visible difference)")
    elif sel.agree:
        _note("candidates_agree")
    updates: Dict[str, Any] = {"consensus": consensus}
    if chosen is not first:
        _note("candidate_selected")
        updates.update(sql=chosen.sql, sql_source=chosen.source, warnings=chosen.warnings)
    return updates, candidates, None


def _rows_mark(rows: List[Dict[str, Any]]) -> str:
    import hashlib
    return hashlib.sha256(repr([list(r.values()) for r in rows]).encode()).hexdigest()


def node_execute(state: AgentState) -> AgentState:
    updates, candidates, error = _run_candidates(state)
    if error:
        return error
    state = {**state, **updates}
    sql = state["sql"]
    out = next(c.result for c in candidates if c.sql == sql and c.ran)

    restricted = restricted_result_columns(out["columns"])
    if restricted:
        _note("sensitive_output")
        return {"validation_error": f"Result contained restricted columns: {', '.join(restricted)}",
                "error_code": "sensitive_output", "done": False}
    rows, suppressed = suppress_small_cells(out["columns"], list(out["rows"]),
                                            get_policy().limit("small_cell_min_count", 0))
    warnings = list(state.get("warnings") or [])
    if suppressed:
        _note("small_cells_suppressed")
        warnings.append(f"small_cells_suppressed:{suppressed}")
    chart = choose_chart(out["columns"], rows, state["question"])
    from .answer_checks import is_empty, result_checks
    empty = is_empty(rows)
    if empty:
        answer = grounded_answer(state["question"], out["columns"], rows, chart)
    elif state.get("agent_answer") and not state.get("retry_count"):
        answer = state["agent_answer"]
    elif (state.get("cached_answer") or {}).get("rows") == _rows_mark(rows):
        answer = state["cached_answer"]["text"]  # the same rows as when it was written, so still true
    else:
        answer = summarize_with_llm(state["question"], out["columns"], rows, chart)
        if state.get("gap"):  # the model stopped before it could say so itself
            answer = f"{state['gap']} {answer}"
    spec = _spec_from_state(state.get("query_spec"))
    checks = result_checks(out["columns"], rows, spec.top_n if spec else None)
    if empty:
        diagnosis = _diagnose_empty(state, sql)
        checks += [{"code": "empty_diagnosis", "message": d} for d in diagnosis]
        if diagnosis:
            answer = f"{answer} {' '.join(diagnosis)}"
    if state.get("cache_key") and not state.get("cached"):
        cache.sql_cache.set(state["cache_key"], {"sql": sql, "query_spec": state.get("query_spec") or {},
                                                 "selected_tables": state.get("selected_tables") or [],
                                                 "class_reason": state.get("class_reason"),
                                                 # Kept so a follow-up to a cached answer can refine its plan.
                                                 "governed_plan": state.get("governed_plan")
                                                 if _source(state) == "compiled" else None,
                                                 "answer": {"text": state["agent_answer"], "rows": _rows_mark(rows)}
                                                 if state.get("agent_answer") else None})
    from .answer_checks import confidence
    source = "cached" if state.get("cached") else _source(state)
    return {**updates, "columns": out["columns"], "rows": rows, "row_count": len(rows),
            "truncated": out["truncated"] or bool(state.get("row_detail_capped") and out["truncated"]),
            "chart": chart, "answer": answer, "warnings": warnings, "done": True,
            "validation_error": None, "error_code": None,
            "checks": checks,
            "assumptions": list(dict.fromkeys((state.get("agent_assumptions") or []) + _assumptions(state, sql))),
            "confidence": confidence(source, state.get("consensus"), bool(state.get("retry_count")), checks, empty,
                                     state.get("review"))}


def _dimension_names() -> Dict[str, str]:
    """column -> governed dimension name (d_year -> year), for readable messages."""
    model = get_layer().model
    if model is None:
        return {}
    return {d.columns[0].lower(): d.name.replace("_", " ") for d in model.dimensions.values() if len(d.columns) == 1}


def _diagnose_empty(state: AgentState, sql: str) -> List[str]:
    from .answer_checks import diagnose_empty

    def rows(query: str) -> Optional[List[Dict[str, Any]]]:
        out, error = _run_sql(query, state, optional=True)
        return None if error or not out else list(out.get("rows") or [])
    try:
        return diagnose_empty(sql, rows, _dimension_names(), sql_dialect())
    except Exception as exc:  # a diagnosis must never cost the answer
        log.warning("empty-result diagnosis failed: %s", exc)
        return []


def _assumptions(state: AgentState, sql: str) -> List[str]:
    from .answer_checks import assumptions
    from .consensus import read_sql
    try:
        layer = get_layer()
        model = layer.model
        reading = read_sql(sql, sql_dialect())
        filters = sorted(reading.filters) if reading else []
        tables = reading.tables if reading else set()
        if model is not None:
            date_columns = [c for d in model.dimensions.values() if d.role == "date" for c in d.columns]
            facts = {layer.physical(f.table).lower() for f in model.facts.values() if "date" in f.roles}
            uses_fact = bool(tables & facts)
        else:
            default = layer.default_time()
            date_columns = [default[1]] if default else []
            uses_fact = bool(default and default[0].lower() in tables)
        names = _dimension_names()
        spec = _spec_from_state(state.get("query_spec"))
        values = [(names.get(f.column.lower(), f.column.replace("_", " ")), str(f.value))
                  for f in (spec.filters if spec else []) if f.column and f.value is not None
                  and f.operator == "equals"]
        plan = state.get("governed_plan") if _source(state) == "compiled" else None
        for f in (plan or {}).get("filters") or []:
            if f.get("operator", "equals") in ("equals", "in"):
                label = f.get("dimension", "").replace("_", " ")
                values += [(label, str(v)) for v in f.get("values") or [] if (label, str(v)) not in values]
        out = assumptions(state.get("question", ""), layer.time.as_of or None, plan, model, filters, date_columns,
                          uses_fact, values, live=layer.time.live)
        return list(dict.fromkeys(out))
    except Exception as exc:
        log.warning("assumptions failed: %s", exc)
        return []


def _source(state: Dict[str, Any]) -> Optional[str]:
    """verified | compiled | generated for the SQL that ran; repaired SQL is always generated."""
    if not state.get("sql"):
        return None
    if state.get("retry_count"):
        return "generated"
    if state.get("sql_source"):
        return state["sql_source"]
    return "verified" if state.get("trusted_sql") else "compiled" if state.get("compiled_sql") else "generated"


def _deterministic_repair(sql: str, code: Optional[str]) -> Optional[str]:
    """Fix mechanical errors in code instead of spending an LLM call."""
    if code != "limit_invalid":
        return None
    try:
        import sqlglot
        dialect = sql_dialect()
        tree = sqlglot.parse_one(sql, read=dialect)
        for limit in list(tree.find_all(exp.Limit)):
            if not (isinstance(limit.expression, exp.Literal) and limit.expression.is_int):
                limit.set("expression", exp.Literal.number(get_settings().MAX_ROWS))
        return tree.sql(dialect=dialect, comments=False)
    except Exception:
        return None


def node_repair(state: AgentState) -> AgentState:
    settings = get_settings()
    rc = state.get("retry_count", 0) + 1
    code = state.get("error_code")
    fixed = _deterministic_repair(state.get("sql", ""), code)
    if fixed:
        _note("deterministic_repair")
        return {"sql": fixed, "retry_count": rc}
    # The escalation model is a paid escape hatch, not the normal repair path:
    # used once per question, and only for semantic/execution/cost failures
    # (mechanical policy errors are fixable by the default model).
    escalation_model = settings.LLM_ESCALATION_MODEL.strip()
    eligible = code is None or str(code).startswith(ESCALATION_PREFIXES)
    use_escalation = bool(
        escalation_model
        and escalation_model != settings.LLM_MODEL
        and active_provider() != "gemini"  # the escalation model is a local Ollama model
        and eligible
        and not state.get("escalation_attempted", False)
    )
    model = escalation_model if use_escalation else None
    error = state.get("validation_error", "")
    try:
        fixed = repair_sql_with_llm(state["question"], state.get("sql", ""),
                                    f"[{code}] {error}" if code else error,
                                    state.get("schema_context", ""), model=model)
    except GuardrailError as e:
        _note(e.code)
        return {"validation_error": e.detail, "error_code": e.code, "retry_count": rc}
    log.info("repair attempt %d using %s: %s", rc, model or active_model_id(), redact(fixed))
    return {"sql": fixed, "retry_count": rc,
            "escalation_attempted": state.get("escalation_attempted", False) or use_escalation}


def node_clarify(state: AgentState) -> AgentState:
    qs = state.get("clarification_questions") or ["Could you clarify what you'd like to know?"]
    answer = ("I need a bit more detail before I query the database:\n" +
              "\n".join(f"{i+1}. {q}" for i, q in enumerate(qs)))
    return {"answer": answer, "done": True, "columns": [], "rows": [],
            "chart": {"type": "none", "reason": "clarification needed"}}


def node_offtrack(state: AgentState) -> AgentState:
    """Decline without querying: unrelated, missing-data and unsupported requests."""
    label = state.get("classification")
    reason = state.get("class_reason", "")
    snap = get_schema_snapshot()
    domains = ", ".join(data_domains(snap.table_names(), get_settings().TABLE_PREFIX or "", limit=24))
    examples = _examples_sentence(_domain_text()[3])
    # The model's own reason says what is missing; the fixed ones add nothing.
    why = f"\n\n**Why:** {reason}" if reason and state.get("error_code") is None else ""
    if label == "unrelated":
        _note("out_of_scope")
        answer = state.get("reply") or ("That's outside what I can help with. I only answer questions about the connected business "
                  f"data, and I don't answer general-knowledge, coding or other unrelated requests.\n\n"
                  f"Available data: {domains}.\n\n{examples}")
    elif label == "not_in_schema":
        _note("not_in_schema")
        answer = ("That's a data question, but the connected database doesn't contain the information needed "
                  f"to answer it, so I won't guess.{why}\n\nAvailable data: {domains}.")
    else:
        answer = (state.get("reply") if state.get("error_code") is None else "") or (
                  f"I can't run that as a read-only analytics query. {reason} "
                  "I can answer read-only questions about the connected data (totals, trends, comparisons, top-N).")
    return {"answer": answer, "done": True, "columns": [], "rows": [], "row_count": 0,
            "chart": {"type": "none", "reason": label or "offtrack"}}


def node_giveup(state: AgentState) -> AgentState:
    code = state.get("error_code")
    if code in SERVICE_ERRORS:
        answer = public_message(code)
    else:
        answer = (f"I couldn't build a safe query for that. {public_message(code)} "
                  "Try rephrasing with a specific metric, date range, or grouping.")
    return {"answer": answer, "done": True, "columns": [], "rows": [], "row_count": 0,
            "chart": {"type": "none", "reason": "validation failed"}}


# ---- routing ----
def route_after_cache(state: AgentState) -> str:
    # With the kill switch on, even cached SQL is not run; classify decides the reply.
    return "execute" if state.get("cached") and generation_enabled()[0] else "classify"


def generation_enabled() -> Tuple[bool, str]:
    """Kill switch: config flag, overridable at runtime by an admin (shared via Redis)."""
    from .ops_state import kill_switch_state
    state = kill_switch_state()
    return state["enabled"], state.get("reason") or ""


def node_disabled(state: AgentState) -> AgentState:
    _, reason = generation_enabled()
    answer = "Data questions are temporarily turned off by an administrator."
    if reason:
        answer += f" Reason: {reason}."
    answer += " Please try again later; help and table browsing still work."
    _note("generation_disabled")
    return {"answer": answer, "done": True, "error_code": "generation_disabled", "columns": [], "rows": [],
            "row_count": 0, "chart": {"type": "none", "reason": "SQL generation disabled"}}


def route_after_classify(state: AgentState) -> str:
    label = state.get("classification")
    if state.get("answer") and label in ("table_change", "unsupported"):
        return "change_table"
    if label in ("in_scope", "ambiguous") and not generation_enabled()[0]:
        return "disabled"
    if label == "in_scope":
        return "retrieve"
    if label == "schema_request":
        return "schema"
    if label == "assistant_info":
        return "assistant_info"
    if label == "ambiguous":
        return "clarify"
    if label == "unavailable":
        return "giveup"
    return "offtrack"


def route_after_validate(state: AgentState) -> str:
    if not state.get("validation_error"):
        return "execute"
    if state.get("error_code") in NON_REPAIRABLE:
        return "giveup"
    if state.get("retry_count", 0) >= get_settings().MAX_REPAIR_RETRIES:
        return "giveup"
    return "repair"


def route_after_execute(state: AgentState) -> str:
    if state.get("validation_error") and state.get("cached"):
        # A cached query has no schema context to repair from; drop it.
        if state.get("cache_key"):
            cache.sql_cache.delete(state["cache_key"])
        return "giveup"
    return route_after_validate(state)


def route_after_generate(state: AgentState) -> str:
    if state.get("fatal"):
        return "giveup"
    return "unhandled" if state.get("unhandled_fallback") else "validate"


def route_after_repair(state: AgentState) -> str:
    return "giveup" if state.get("error_code") in NON_REPAIRABLE else "validate"


def _timed(name: str, fn):
    def wrapper(state: AgentState) -> AgentState:
        with timed(name, state.get("request_id")):
            return fn(state)
    wrapper.__name__ = fn.__name__
    return wrapper


def build_graph():
    g = StateGraph(AgentState)
    nodes = {
        "cache_lookup": node_cache_lookup, "classify": node_classify, "retrieve": node_retrieve,
        "schema": node_schema_answer, "assistant_info": node_assistant_info, "generate": node_generate,
        "unhandled": node_unhandled_fallback, "validate": node_validate, "execute": node_execute,
        "repair": node_repair, "clarify": node_clarify, "offtrack": node_offtrack, "giveup": node_giveup,
        "no_data": node_no_data, "disabled": node_disabled, "investigate": node_investigate,
        "change_table": node_table_change,
    }
    for name, fn in nodes.items():
        g.add_node(name, _timed(name, fn))
    g.set_entry_point("cache_lookup")
    g.add_conditional_edges("cache_lookup", route_after_cache, {"execute": "execute", "classify": "classify"})
    g.add_conditional_edges("classify", route_after_classify,
                            {"retrieve": "retrieve", "schema": "schema", "assistant_info": "assistant_info",
                             "clarify": "clarify", "offtrack": "offtrack", "disabled": "disabled",
                             "giveup": "giveup", "change_table": "change_table"})
    g.add_conditional_edges("retrieve", route_after_retrieve,
                            {"generate": "generate", "no_data": "no_data", "investigate": "investigate"})
    g.add_conditional_edges("investigate", route_after_investigate,
                            {"validate": "validate", "clarify": "clarify", "offtrack": "offtrack", "giveup": "giveup"})
    g.add_conditional_edges("generate", route_after_generate,
                            {"validate": "validate", "unhandled": "unhandled", "giveup": "giveup"})
    g.add_conditional_edges("validate", route_after_validate,
                            {"execute": "execute", "repair": "repair", "giveup": "giveup"})
    g.add_conditional_edges("repair", route_after_repair, {"validate": "validate", "giveup": "giveup"})
    # Execution failures carry validation_error and get the same bounded repair path.
    g.add_conditional_edges("execute", route_after_execute,
                            {"execute": END, "repair": "repair", "giveup": "giveup"})
    for terminal in ("schema", "assistant_info", "clarify", "offtrack", "giveup", "unhandled", "no_data", "disabled",
                     "change_table"):
        g.add_edge(terminal, END)
    return g.compile()


_GRAPH = None


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


def _initial_state(question: str, history: Optional[List[Dict[str, Any]]], request_id: str, role: str) -> AgentState:
    return {"question": question, "history": history or [], "retry_count": 0, "request_id": request_id, "role": role}


def _answered_by(trace: RequestTrace) -> Optional[str]:
    """provider:model that generated this answer, or None when no model was called."""
    if not trace.llm_calls:
        return None
    settings = get_settings()
    provider = trace.provider or settings.LLM_PROVIDER
    model = (trace.model or settings.GEMINI_MODEL) if provider == "gemini" else settings.LLM_MODEL
    return f"{provider}:{model}"


def _result(out: Dict[str, Any], trace: RequestTrace) -> Dict[str, Any]:
    trace_data = trace.as_dict()
    # Verified / compiled: the SQL that ran came from a verified example or the
    # governed compiler and was never sent back to the model for repair.
    source = _source(out)
    chart = out.get("chart", {"type": "table"})
    rows = out.get("rows", [])
    return {
        "request_id": trace.request_id,
        "model": _answered_by(trace),
        "classification": out.get("classification"),
        "class_reason": out.get("class_reason"),
        "query_spec": out.get("query_spec", {}),
        "clarification_questions": out.get("clarification_questions", []),
        "selected_tables": out.get("selected_tables", []),
        "sql": out.get("sql") or None,
        "validation_error": out.get("validation_error"),
        "error_code": out.get("error_code"),
        "warnings": out.get("warnings", []),
        "cached": bool(out.get("cached")),
        # Where the SQL came from: a verified example, the cache, or the model.
        "answer_source": ("cached" if out.get("cached") else source) if source else None,
        # The governed plan behind compiled SQL; a follow-up question refines it.
        "governed_plan": out.get("governed_plan") if source == "compiled" or out.get("cached") else None,
        # How a structure question was read; a short reply ("and for crashes?") continues it.
        "schema_plan": out.get("schema_plan"),
        # A proposed change to the user's own table and its state (app/table_changes.py).
        "table_change": out.get("table_change"),
        "verified_example": out.get("trusted_question") if source == "verified" and not out.get("cached") else None,
        # Several SQL candidates: how many ran, whether they agreed, the other reading if not.
        "consensus": out.get("consensus"),
        # The answering loop's steps: what it looked up and which queries it tried.
        "investigation": out.get("investigation") or [],
        "checks": out.get("checks") or [],
        "assumptions": out.get("assumptions") or [],
        "confidence": out.get("confidence"),
        "repair_count": out.get("retry_count", 0),
        "columns": out.get("columns", []),
        "rows": out.get("rows", []),
        "row_count": out.get("row_count", 0),
        "truncated": out.get("truncated", False),
        "chart": chart,
        "answer": out.get("answer", ""),
        "trace": trace_data,
        "interpretation": presentation.interpretation(out.get("query_spec"), chart, out.get("selected_tables"))
        if out.get("sql") else "",
        "steps": presentation.steps(trace_data),
        "llm_calls": trace_data.get("llm_calls", 0),
        "repaired": bool(out.get("retry_count")),
        "follow_ups": presentation.follow_ups(out.get("question") or "", out.get("columns", []), rows, chart,
                                              out.get("query_spec"))
        if out.get("sql") and "\n" not in (out.get("question") or "") else [],
    }


def run_question(question: str, history: Optional[List[Dict[str, Any]]] = None,
                 request_id: Optional[str] = None, role: str = "local",
                 provider: Optional[str] = None, principal: str = "local") -> Dict[str, Any]:
    cache.configure_from_settings(get_settings())
    trace = start_trace(request_id, provider=provider, principal=principal, role=role)
    try:
        out = get_graph().invoke(_initial_state(question, history, trace.request_id, role))
    finally:
        end_trace(trace.request_id)
    return _result(out, trace)


def run_question_stream(question: str, history: Optional[List[Dict[str, Any]]] = None,
                        request_id: Optional[str] = None, role: str = "local",
                        provider: Optional[str] = None, principal: str = "local",
                        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None
                        ) -> Iterator[Tuple[str, Dict[str, Any]]]:
    """Yield progress events as the workflow runs, then ("final", result).

    Per completed node: ("status", {stage, node}) and ("step", {node, label, ms}).
    As soon as they are known: ("plan", {interpretation, tables}) after planning,
    ("sql", {sql, tables, repaired, cached}) once the SQL has passed validation
    (before it runs), and ("result", {columns, rows, row_count, truncated, chart})
    after execution. ``on_event`` receives out-of-band notices raised inside a
    node, such as ("wait", {...}) while a hosted model's quota is paced.
    """
    cache.configure_from_settings(get_settings())
    trace = start_trace(request_id, provider=provider, principal=principal, role=role)
    trace.on_event = on_event
    state: Dict[str, Any] = dict(_initial_state(question, history, trace.request_id, role))
    plan_sent = False
    try:
        for update in get_graph().stream(dict(state), stream_mode="updates"):
            for node, delta in (update or {}).items():
                delta = delta or {}
                state.update(delta)
                yield "status", {"stage": STAGES.get(node, node), "node": node}
                if node in presentation.STEP_LABELS:
                    yield "step", {"node": node, "label": presentation.STEP_LABELS[node],
                                   "ms": trace.timings.get(node), "ok": not delta.get("validation_error")}
                if not plan_sent and node in ("retrieve", "cache_lookup") and (
                        delta.get("query_spec") is not None or delta.get("selected_tables")):
                    plan_sent = True
                    yield "plan", {"interpretation": presentation.interpretation(
                        state.get("query_spec"), None, state.get("selected_tables")),
                        "tables": list(state.get("selected_tables") or [])}
                sql_ready = (node == "validate" and not delta.get("validation_error")) or \
                    (node == "cache_lookup" and delta.get("cached"))
                if sql_ready and state.get("sql"):
                    yield "sql", {"sql": state["sql"], "tables": list(state.get("selected_tables") or []),
                                  "repaired": bool(state.get("retry_count")), "cached": bool(state.get("cached"))}
                if node == "execute" and delta.get("done"):
                    yield "result", {"columns": state.get("columns", []), "rows": state.get("rows", []),
                                     "row_count": state.get("row_count", 0),
                                     "truncated": bool(state.get("truncated")),
                                     "chart": state.get("chart") or {"type": "table"}}
    finally:
        trace.on_event = None
        end_trace(trace.request_id)
    yield "final", _result(state, trace)

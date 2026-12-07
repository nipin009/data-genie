"""Agent-level production hardening: semantic layer, time zone, decimals,
model-call resilience, log redaction and retention."""
from decimal import Decimal
from types import SimpleNamespace

import pytest
import yaml

from app import semantic_layer as sl
from app.schema_introspection import ColumnInfo, SchemaSnapshot, TableInfo

LAYER = {
    "version": "t1",
    "domain": {"name": "Genie", "subject": "sales data", "summary": "orders and customers",
               "example_questions": ["Revenue by month"]},
    "time": {"timezone": "Asia/Kolkata", "default": {"table": "orders", "column": "order_date"}},
    "column_policy": "catalog",
    "tables": {
        "orders": {"description": "Orders", "synonyms": ["sales"],
                   "columns": {"order_id": "", "customer_id": "", "order_date": "", "total_amount": "", "status": ""},
                   "enums": {"status": ["open", "shipped"]}},
        "customers": {"description": "Customers", "columns": {"customer_id": "", "country": ""}},
    },
    "metrics": [
        {"name": "revenue", "description": "", "expression": "SUM(o.total_amount)", "tables": ["orders"],
         "synonyms": ["revenue", "sales"]},
        {"name": "net_revenue", "description": "", "expression": "SUM(o.total_amount) - 0", "tables": ["orders"],
         "synonyms": ["net revenue"], "supersedes": ["revenue"]},
    ],
    "examples": [
        {"question": "Orders by country", "tags": ["country"],
         "sql": "SELECT c.country, COUNT(*) FROM dg_orders o JOIN dg_customers c ON c.customer_id = o.customer_id "
                "GROUP BY c.country LIMIT 10"},
        {"question": "Bad join", "tags": ["bad"],
         "sql": "SELECT c.country FROM dg_orders o JOIN dg_customers c ON c.country = o.status LIMIT 10"},
    ],
}


def _col(name):
    return ColumnInfo(name, "TEXT", True)


def _snapshot():
    tables = {
        "dg_orders": TableInfo("dg_orders", [_col(c) for c in
                                            ("order_id", "customer_id", "order_date", "total_amount", "status",
                                             "internal_note")], ["order_id"]),
        "dg_customers": TableInfo("dg_customers", [_col(c) for c in ("customer_id", "country", "email")],
                                  ["customer_id"]),
        "dg_audit": TableInfo("dg_audit", [_col("id")], ["id"]),
    }
    return SchemaSnapshot(tables, [("dg_orders", "customer_id", "dg_customers", "customer_id")], "v0")


@pytest.fixture
def layer(monkeypatch):
    parsed = sl.parse(yaml.safe_load(yaml.safe_dump(LAYER)), "abc123")
    monkeypatch.setattr(sl, "get_layer", lambda: parsed)
    return parsed


# ---- semantic layer -------------------------------------------------------
@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["metrics"].append({"name": "x", "expression": "1", "tables": ["nope"]}), "not in the layer"),
    (lambda d: d["tables"]["orders"]["enums"].update({"missing": ["a"]}), "not a listed column"),
    (lambda d: d["time"].update({"timezone": "Mars/Base"}), "unknown time zone"),
    (lambda d: d.update({"column_policy": "everything"}), "column_policy"),
    (lambda d: d["time"]["default"].update({"column": "ship_date"}), "not a listed column"),
])
def test_malformed_layer_is_rejected(mutate, message):
    data = yaml.safe_load(yaml.safe_dump(LAYER))
    mutate(data)
    with pytest.raises((sl.SemanticLayerError, ValueError), match=message):
        sl.parse(data)


def test_default_deny_hides_unlisted_tables_and_columns(layer):
    snap = sl.apply_to_snapshot(_snapshot())
    assert set(snap.tables) == {"dg_orders", "dg_customers"}  # dg_audit not approved
    assert "internal_note" not in snap.tables["dg_orders"].column_names
    assert "email" not in snap.tables["dg_customers"].column_names
    assert snap.join_edges == [("dg_orders", "customer_id", "dg_customers", "customer_id")]
    assert snap.version.endswith("-abc123")


def test_join_edge_dropped_when_key_column_hidden(layer):
    layer.tables["customers"] = sl.TableSpec("customers", columns={"country": ""})
    snap = sl.apply_to_snapshot(_snapshot())
    assert snap.join_edges == []


def test_examples_must_pass_the_sql_policy(layer):
    sl.apply_to_snapshot(_snapshot())
    assert layer.rejected_examples == ["Bad join"]
    assert [e.question for e in layer.active_examples()] == ["Orders by country"]


def test_strict_mode_fails_on_layer_database_mismatch(layer):
    layer.tables["refunds"] = sl.TableSpec("refunds", columns={"refund_id": ""})
    with pytest.raises(sl.SemanticLayerError, match="dg_refunds"):
        sl.apply_to_snapshot(_snapshot(), strict=True)


def test_more_specific_metric_supersedes_general_one(layer):
    from app.metrics import find_metrics
    assert [m.name for m in find_metrics("net revenue by month")] == ["net_revenue"]
    assert [m.name for m in find_metrics("sales by month")] == ["revenue"]


def test_without_legacy_rules_only_neutral_parsing_runs(layer):
    from app.query_spec import build_query_spec
    spec = build_query_spec("total revenue in 2024 for shipped orders, top 5")
    assert spec.metrics == [] and spec.required_outputs == []  # retail rules are off
    assert [(f.field, f.operator, f.value) for f in spec.filters] == [("order_date", "year", 2024)]
    assert spec.top_n == 5


def test_last_month_binds_to_the_layer_time_column(layer):
    from app.query_spec import build_query_spec
    f = build_query_spec("revenue last month").filters[0]
    assert (f.table, f.column, f.source) == ("dg_orders", "order_date", "date_resolver")


def test_no_default_time_column_means_no_date_filters(layer, monkeypatch):
    from app.query_spec import build_query_spec
    monkeypatch.setattr(layer, "time", sl.TimeSpec("UTC"))
    assert build_query_spec("revenue last month in 2024").filters == []


def test_help_text_comes_from_the_layer(layer):
    from app.graph import node_assistant_info
    out = node_assistant_info({"question": "hi"})["answer"]
    assert "Genie" in out and "sales data" in out and "store" not in out


def test_generator_excludes_personal_data_columns(monkeypatch):
    from scripts import generate_semantic_layer as gen
    monkeypatch.setattr(gen, "get_policy", lambda: SimpleNamespace(sensitive_columns=["email"]))
    out = gen.merge({}, {"dg_people": ["person_id", "email", "work_phone", "country"]}, "dg_")
    assert list(out["tables"]["people"]["columns"]) == ["person_id", "country"]


# ---- time zone and numbers --------------------------------------------------
def test_business_timezone_precedence(layer, monkeypatch):
    from app import timeutil
    monkeypatch.setattr("app.config.get_settings", lambda: SimpleNamespace(BUSINESS_TIMEZONE=""))
    assert timeutil.business_timezone() == "Asia/Kolkata"
    monkeypatch.setattr("app.config.get_settings", lambda: SimpleNamespace(BUSINESS_TIMEZONE="Europe/Berlin"))
    assert timeutil.business_timezone() == "Europe/Berlin"


def test_invalid_business_timezone_setting_is_rejected(monkeypatch):
    from app.config import Settings
    with pytest.raises(ValueError):
        Settings(BUSINESS_TIMEZONE="Nowhere/City")


def test_money_rounds_half_up_from_the_printed_value():
    from app.answer import _fmt
    assert _fmt(753644.965) == "753,644.97"  # the float is 753644.96499...
    assert _fmt(Decimal("753644.965000")) == "753,644.97"
    assert _fmt(2.5) == "2.50"
    assert _fmt(12) == "12"


# ---- model-call resilience --------------------------------------------------
def test_circuit_breaker_opens_then_allows_one_trial(monkeypatch):
    from app import llm
    clock = [100.0]
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock[0])
    b = llm.CircuitBreaker(threshold=2, cooldown=30)
    b.failure()
    assert b.allow()
    b.failure()
    assert not b.allow()
    clock[0] += 31
    assert b.allow() and not b.allow()  # exactly one half-open trial
    b.success()
    assert b.allow() and not b.is_open


class _FakeHTTP:
    def __init__(self, behaviour):
        self.behaviour, self.calls = behaviour, []

    def post(self, url, json, timeout):
        import httpx
        self.calls.append((url, json["model"], round(timeout)))
        outcome = self.behaviour[json["model"]]
        if outcome == "timeout":
            raise httpx.ReadTimeout("slow")
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"message": {"content": outcome}, "eval_count": 1})


def _llm_settings(**overrides):
    base = dict(LLM_PROVIDER="ollama", LLM_BASE_URL="http://primary", LLM_MODEL="small", LLM_TIMEOUT_SECONDS=30,
                LLM_MAX_CONCURRENCY=2, LLM_FALLBACK_MODEL="big", LLM_FALLBACK_BASE_URL="http://fallback",
                LLM_BREAKER_FAILURES=2, LLM_BREAKER_COOLDOWN_SECONDS=60, LLM_TEMPERATURE=0.0, LLM_SEED=7)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_fallback_route_answers_when_primary_times_out(monkeypatch):
    from app import llm
    fake = _FakeHTTP({"small": "timeout", "big": "SELECT 1"})
    monkeypatch.setattr(llm, "get_settings", lambda: _llm_settings())
    monkeypatch.setattr(llm, "_http", lambda: fake)
    llm.reset_breakers()
    assert llm._interaction("sys", "user") == "SELECT 1"
    assert [c[:2] for c in fake.calls] == [("http://primary/api/chat", "small"), ("http://fallback/api/chat", "big")]
    # After the breaker opens, the primary is skipped without waiting for a timeout.
    llm._interaction("sys", "user")
    fake.calls.clear()
    llm._interaction("sys", "user")
    assert [c[1] for c in fake.calls] == ["big"]
    llm.reset_breakers()


def test_decoding_is_deterministic(monkeypatch):
    from app import llm
    seen = {}

    class Capture(_FakeHTTP):
        def post(self, url, json, timeout):
            seen.update(json["options"])
            return super().post(url, json, timeout)
    monkeypatch.setattr(llm, "get_settings", lambda: _llm_settings(LLM_FALLBACK_MODEL=""))
    monkeypatch.setattr(llm, "_http", lambda: Capture({"small": "ok"}))
    llm.reset_breakers()
    llm._interaction("sys", "user")
    assert seen["temperature"] == 0.0 and seen["seed"] == 7


def test_model_calls_respect_the_request_deadline(monkeypatch):
    from app import llm, trace as tr
    fake = _FakeHTTP({"small": "ok"})
    monkeypatch.setattr(llm, "get_settings", lambda: _llm_settings(LLM_FALLBACK_MODEL=""))
    monkeypatch.setattr(llm, "_http", lambda: fake)
    llm.reset_breakers()
    t = tr.start_trace("deadline-test", deadline_s=10)
    try:
        llm._interaction("sys", "user")
        assert fake.calls[0][2] <= 10  # call timeout capped by the time left
        t.started -= 20
        from app.guardrails.errors import GuardrailError
        with pytest.raises(GuardrailError) as err:
            llm._interaction("sys", "user")
        assert err.value.code == "deadline_exceeded"
    finally:
        tr.end_trace("deadline-test")


# ---- logs and retention ------------------------------------------------------
def test_redaction_hides_user_text(monkeypatch):
    from app import logging_config
    monkeypatch.setattr("app.config.get_settings",
                        lambda: SimpleNamespace(LOG_REDACT_TEXT=True, APP_ENV="development"))
    out = logging_config.redact("revenue for jane@example.com")
    assert "jane" not in out and out.startswith("<28 chars #")
    monkeypatch.setattr("app.config.get_settings",
                        lambda: SimpleNamespace(LOG_REDACT_TEXT=None, APP_ENV="development"))
    assert logging_config.redact("abc") == "abc"


def test_purge_removes_only_old_records(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine, text
    from app import conversation_store as store
    engine = create_engine(f"sqlite:///{tmp_path / 'memory.db'}")
    monkeypatch.setattr(store, "get_engine", lambda: engine)
    old_cid = store.get_or_create(None, "u1")
    new_cid = store.get_or_create(None, "u1")
    store.append(old_cid, "user", "old question", owner_id="u1")
    store.append(new_cid, "user", "new question", owner_id="u1")
    store.log_request(old_cid, "old question", None, 5)
    old = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
    with engine.begin() as conn:
        conn.execute(text("UPDATE datagenie_sessions SET updated_at = :t WHERE conversation_id = :c"),
                     {"t": old, "c": old_cid})
        conn.execute(text("UPDATE datagenie_request_logs SET created_at = :t"), {"t": old})
    counts = store.purge_older_than(90)
    assert counts["sessions"] == 1 and counts["messages"] == 1 and counts["request_logs"] == 1
    with engine.connect() as conn:
        assert conn.execute(text("SELECT conversation_id FROM datagenie_sessions")).scalars().all() == [new_cid]


# ---- provider switch: local Ollama or Gemini --------------------------------
class _GeminiHTTP:
    def __init__(self, status=200, body=None):
        self.status, self.calls = status, []
        self.body = body or {"candidates": [{"content": {"parts": [
            {"text": "thinking...", "thought": True}, {"text": "SELECT 1"}]}}],
            "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 3}}

    def post(self, url, json, timeout, headers=None):
        import httpx
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        request = httpx.Request("POST", url)
        response = httpx.Response(self.status, json=self.body, request=request)
        return response


def _gemini_settings(**overrides):
    base = _llm_settings(LLM_FALLBACK_MODEL="", LLM_PROVIDER="ollama", GOOGLE_API_KEY="test-key",
                         GEMINI_MODEL="gemini-3.1-flash-lite", GEMINI_MAX_CONCURRENCY=4,
                         GEMINI_BASE_URL="https://gl.example/v1beta", GEMINI_THINKING_LEVEL="",
                         GEMINI_TEMPERATURE=None)
    for k, v in overrides.items():
        setattr(base, k, v)
    return base


def test_request_can_switch_to_gemini(monkeypatch):
    from app import llm, trace as tr
    fake = _GeminiHTTP()
    monkeypatch.setattr(llm, "get_settings", lambda: _gemini_settings())
    monkeypatch.setattr(llm, "_http", lambda: fake)
    llm.reset_breakers()
    tr.start_trace("gem-1", deadline_s=0, provider="gemini")
    try:
        assert llm.active_model_id() == "gemini:gemini-3.1-flash-lite"
        out = llm._interaction("sys", "user", response_schema={"type": "object"}, max_tokens=64)
    finally:
        tr.end_trace("gem-1")
    assert out == "SELECT 1"  # thought parts are dropped
    call = fake.calls[0]
    assert call["url"] == "https://gl.example/v1beta/models/gemini-3.1-flash-lite:generateContent"
    assert call["headers"] == {"x-goog-api-key": "test-key"} and "test-key" not in call["url"]
    cfg = call["json"]["generationConfig"]
    assert cfg["responseMimeType"] == "application/json" and cfg["responseJsonSchema"] == {"type": "object"}
    assert cfg["maxOutputTokens"] == 64 and "temperature" not in cfg and "thinkingConfig" not in cfg
    assert call["json"]["systemInstruction"]["parts"][0]["text"] == "sys"


def test_default_provider_is_used_without_a_choice(monkeypatch):
    from app import llm
    monkeypatch.setattr(llm, "get_settings", lambda: _gemini_settings())
    assert llm.active_provider() == "ollama"
    assert llm.active_model_id() == "ollama:small"


def test_gemini_errors_never_leak_the_key_and_quota_trips_breaker(monkeypatch):
    from app import llm, trace as tr
    fake = _GeminiHTTP(status=429, body={"error": {"message": "quota"}})
    monkeypatch.setattr(llm, "get_settings", lambda: _gemini_settings(LLM_BREAKER_FAILURES=1))
    monkeypatch.setattr(llm, "_http", lambda: fake)
    llm.reset_breakers()
    tr.start_trace("gem-2", deadline_s=0, provider="gemini")
    try:
        from app.guardrails.errors import GuardrailError
        with pytest.raises(GuardrailError) as err:  # a quota error is "busy, try again", not a crash
            llm._interaction("sys", "user")
        text = f"{err.value} {getattr(err.value, 'detail', '')}"
        assert err.value.code == "llm_busy" and "429" in text and "test-key" not in text
        with pytest.raises(GuardrailError) as err2:  # breaker open: fail fast, no HTTP call
            llm._interaction("sys", "user")
        assert err2.value.code == "llm_unavailable" and len(fake.calls) == 1
    finally:
        tr.end_trace("gem-2")
        llm.reset_breakers()


def test_models_endpoint_and_unavailable_choice(monkeypatch):
    from fastapi.testclient import TestClient
    from app import llm
    from app.main import app
    monkeypatch.setattr(llm, "_ollama_available", lambda *a: True)
    client = TestClient(app)
    models = {m["id"]: m for m in client.get("/api/models").json()["models"]}
    assert models["ollama"]["available"] is True
    assert models["gemini"]["model"] == "gemini-3.1-flash-lite"
    if not models["gemini"]["available"]:
        r = client.post("/api/chat", json={"message": "how many orders", "model": "gemini"})
        assert r.status_code == 503 and "gemini" in r.json()["detail"]
    assert client.post("/api/chat", json={"message": "x", "model": "gpt"}).status_code == 422

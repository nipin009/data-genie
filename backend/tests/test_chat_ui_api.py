"""Regression tests for the chat UI's backend: progressive streaming events, presentation
extras, multi-series charts, conversations API, analytics and SQL explanations (offline)."""
import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["LLM_PROVIDER"] = "none"
os.environ["TABLE_PREFIX"] = "dg_"

QUESTION = "Total revenue by product category"


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    path = str(tmp_path_factory.mktemp("ui_db") / "ui.db")
    os.environ["DATABASE_URL"] = f"sqlite:///{path}"
    from app.config import get_settings
    get_settings.cache_clear()
    import app.db as dbmod
    import app.graph as gmod
    dbmod.reset_engine()
    gmod.reset_schema_cache()
    from scripts.seed_db import run
    run(scale=0.15, db_url=f"sqlite:///{path}")
    gmod.reset_schema_cache()
    yield path


@pytest.fixture()
def client(seeded):
    from app.main import app
    from app.guardrails.input_guard import rate_limiter
    rate_limiter.reset()
    return TestClient(app)


@pytest.fixture(autouse=True)
def _restore_settings():
    yield
    from app.config import get_settings
    get_settings.cache_clear()


def _events(client, message, conversation_id=None):
    body = {"message": message}
    if conversation_id:
        body["conversation_id"] = conversation_id
    with client.stream("POST", "/api/chat/stream", json=body) as r:
        text = "".join(r.iter_text())
    return [(block.split("\n")[0][7:], json.loads(block.split("\n")[1][6:]))
            for block in text.strip().split("\n\n") if block.startswith("event:")]


# ---- streaming ---------------------------------------------------------------------
def test_stream_sends_sql_before_results_and_results_before_final(client):
    from app import cache
    cache.sql_cache.clear() if hasattr(cache.sql_cache, "clear") else None
    events = _events(client, QUESTION + " please")
    kinds = [k for k, _ in events]
    assert "step" in kinds and "sql" in kinds and "result" in kinds and kinds[-1] == "final"
    assert kinds.index("sql") < kinds.index("result") < kinds.index("final")
    sql = next(p for k, p in events if k == "sql")
    assert sql["sql"].lower().startswith(("select", "with"))
    result = next(p for k, p in events if k == "result")
    assert result["row_count"] >= 1 and result["columns"] and result["chart"]["type"]
    steps = [p for k, p in events if k == "step"]
    assert {"node", "label", "ms", "ok"} <= set(steps[0])
    final = events[-1][1]
    assert final["steps"] and final["llm_calls"] == 0 and isinstance(final["follow_ups"], list)
    assert final["chart"]["ys"]


def test_stream_withholds_sql_when_preview_is_disabled(client, monkeypatch):
    monkeypatch.setenv("ALLOW_SQL_PREVIEW", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    events = _events(client, QUESTION + " now")
    assert "sql" not in [k for k, _ in events]
    assert events[-1][0] == "final" and events[-1][1]["sql"] is None


def test_wait_notices_reach_the_stream_listener(monkeypatch):
    from app import llm
    from app.trace import end_trace, start_trace
    seen = []
    trace = start_trace("wait-test")
    trace.on_event = lambda kind, data: seen.append((kind, data))
    monkeypatch.setattr(llm, "get_settings", lambda: type("S", (), {"GEMINI_REQUESTS_PER_MINUTE": 1})())
    answers = iter([(False, 0.01), (True, 0.0)])
    monkeypatch.setattr(llm, "_local_pace", lambda key, per_minute: next(answers))
    import app.shared_state as shared_state
    monkeypatch.setattr(shared_state, "rate_limit", lambda *a, **k: None)
    try:
        llm._gemini_pace("gemini-test", lambda: 60.0)
    finally:
        end_trace(trace.request_id)
    assert seen and seen[0][0] == "wait" and seen[0][1]["reason"] == "model_quota"


def test_a_failing_listener_never_fails_the_request():
    from app.trace import RequestTrace

    def boom(kind, data):
        raise RuntimeError("client went away")
    trace = RequestTrace("x", on_event=boom)
    trace.notify("wait", {})  # does not raise


# ---- conversations -----------------------------------------------------------------
def test_conversations_are_listed_renamed_and_deleted(client):
    first = client.post("/api/chat", json={"message": "hello"}).json()
    cid = first["conversation_id"]
    listed = client.get("/api/conversations").json()["conversations"]
    mine = next(c for c in listed if c["conversation_id"] == cid)
    assert mine["title"] == "hello" and mine["message_count"] == 2
    assert client.patch(f"/api/conversations/{cid}", json={"title": "Greeting test"}).status_code == 200
    listed = client.get("/api/conversations").json()["conversations"]
    assert next(c for c in listed if c["conversation_id"] == cid)["title"] == "Greeting test"
    assert client.delete(f"/api/conversations/{cid}").status_code == 200
    assert cid not in [c["conversation_id"] for c in client.get("/api/conversations").json()["conversations"]]
    assert client.delete(f"/api/conversations/{cid}").status_code == 404


def test_other_principals_conversations_are_protected(client):
    from app import conversation_store as store
    cid = store.get_or_create(None, owner_id="someone-else")
    store.append(cid, "user", "private question", owner_id="someone-else")
    assert cid not in [c["conversation_id"] for c in client.get("/api/conversations").json()["conversations"]]
    assert client.patch(f"/api/conversations/{cid}", json={"title": "x"}).status_code == 403
    assert client.delete(f"/api/conversations/{cid}").status_code == 403


# ---- analytics ---------------------------------------------------------------------
def test_analytics_reports_timeseries_and_models(client):
    client.post("/api/chat", json={"message": QUESTION})
    body = client.get("/api/dashboard/analytics?bucket=hour").json()
    assert body["bucket"] == "hour" and body["window_requests"] >= 1
    point = body["timeseries"][-1]
    assert {"bucket", "requests", "failures", "p50_latency_ms", "p95_latency_ms"} <= set(point)
    assert body["by_model"] and {"model", "requests", "failure_rate", "avg_llm_calls"} <= set(body["by_model"][0])
    assert client.get("/api/dashboard/analytics?bucket=week").status_code == 422


# ---- explain SQL -------------------------------------------------------------------
def test_explain_sql_accepts_only_one_select(client):
    assert client.post("/api/explain-sql", json={"sql": "DELETE FROM dg_orders"}).status_code == 400
    assert client.post("/api/explain-sql", json={"sql": "SELECT 1; SELECT 2"}).status_code == 400
    # No model is configured offline: a valid SELECT is refused as unavailable, not answered.
    assert client.post("/api/explain-sql", json={"sql": "SELECT 1"}).status_code == 503


# ---- charts --------------------------------------------------------------------------
def test_year_column_is_the_time_axis_not_a_measure():
    from app.visualization import choose_chart
    rows = [{"d_year": y, "store_sales_revenue": 100.0 + y} for y in range(1998, 2003)]
    chart = choose_chart(["d_year", "store_sales_revenue"], rows, "Store sales revenue by year")
    assert chart["type"] == "line" and chart["x"] == "d_year" and chart["ys"] == ["store_sales_revenue"]


def test_long_format_channels_become_one_line_each():
    from app.visualization import choose_chart
    rows = [{"channel": c, "d_year": y, "revenue": 1.0} for c in ("store", "catalog", "web") for y in (2001, 2002)]
    chart = choose_chart(["channel", "d_year", "revenue"], rows, "Compare store, catalog and web revenue by year")
    assert chart["type"] == "line" and chart["x"] == "d_year" and chart["series"] == "channel"


def test_wide_format_measures_are_all_plotted():
    from app.visualization import choose_chart
    rows = [{"d_year": y, "store_revenue": 1.0, "catalog_revenue": 2.0, "web_revenue": 3.0} for y in (2001, 2002)]
    chart = choose_chart(["d_year", "store_revenue", "catalog_revenue", "web_revenue"], rows, "revenue by year")
    assert chart["type"] == "line" and len(chart["ys"]) == 3


def test_single_row_is_a_kpi_and_ids_are_not_measures():
    from app.visualization import choose_chart
    assert choose_chart(["total_revenue"], [{"total_revenue": 5.0}], "total revenue")["type"] == "kpi"
    rows = [{"s_store_sk": i, "s_store_name": f"S{i}", "revenue": float(i)} for i in range(1, 5)]
    chart = choose_chart(["s_store_sk", "s_store_name", "revenue"], rows, "revenue by store")
    assert "s_store_sk" not in chart["ys"] and chart["ys"] == ["revenue"]


def test_two_labels_and_one_measure_make_grouped_bars():
    from app.visualization import choose_chart
    rows = [{"i_category": c, "cd_gender": g, "revenue": 1.0} for c in ("Books", "Music", "Shoes", "Toys") for g in "MF"]
    chart = choose_chart(["i_category", "cd_gender", "revenue"], rows, "revenue by category and gender")
    assert chart["type"] == "bar" and chart["x"] == "i_category" and chart["series"] == "cd_gender"


# ---- presentation ------------------------------------------------------------------
def test_interpretation_and_follow_ups_come_from_plan_and_rows():
    from app import presentation
    spec = {"metrics": [], "dimensions": [], "filters": [{"field": "d_year", "column": "d_year", "operator": "year",
                                                           "value": 2002}], "top_n": 10, "sort_direction": "desc"}
    chart = {"type": "bar", "x": "i_category", "ys": ["web_sales_revenue"], "y": "web_sales_revenue"}
    text = presentation.interpretation(spec, chart)
    assert "web sales revenue" in text and "by category" in text and "year in 2002" in text and "top 10" in text
    rows = [{"i_category": f"C{i}", "web_sales_revenue": float(i)} for i in range(10)]
    ups = presentation.follow_ups("Top 10 item categories by web sales in 2002?", ["i_category", "web_sales_revenue"],
                                  rows, chart, spec)
    assert ups and len(ups) <= 3 and any("bottom 10" in u for u in ups)
    assert presentation.follow_ups("q", [], [], chart) == []
    assert presentation.humanize("ss_ext_sales_price") == "ext sales price"
    assert presentation.humanize("web_revenue") == "web revenue"
    assert presentation.humanize("date_dim.d_year") == "year"


def test_planner_sql_expressions_read_as_words():
    from app import presentation
    spec = {"metrics": ["SUM(ss.ss_ext_sales_price)", "COUNT(DISTINCT c_customer_sk)", "SUM(a) / SUM(b)"]}
    text = presentation.interpretation(spec)
    assert "sum of ext sales price" in text and "count of customer sk" in text and "(calculated)" in text
    assert "SUM(" not in text


def test_grounded_answers_print_years_without_separators():
    from app.answer import grounded_answer
    rows = [{"d_year": 1998, "channel": "web", "total_revenue": 1000.5}] * 6
    text = grounded_answer("revenue by year", ["d_year", "channel", "total_revenue"], rows)
    assert "d_year=1998" in text and "1,998" not in text and "1,000.50" in text


def test_grounded_answer_summarises_each_series():
    from app.answer import grounded_answer
    from app.visualization import choose_chart
    wide = [{"d_year": y, "store_revenue": 100.0 + y, "web_revenue": 10.0 + y} for y in (2000, 2001, 2002)]
    cols = ["d_year", "store_revenue", "web_revenue"]
    text = grounded_answer("revenue by year", cols, wide, choose_chart(cols, wide, "revenue by year"))
    assert "- **Store revenue**: 2,100.00 in 2000 → 2,102.00 in 2002" in text and "**Web revenue**" in text
    long = [{"channel": c, "d_year": y, "revenue": float(y) + (5 if c == "web" else 0)} for c in ("store", "web") for y in (2001, 2002)]
    cols = ["channel", "d_year", "revenue"]
    text = grounded_answer("revenue by channel by year", cols, long, choose_chart(cols, long, "revenue"))
    assert "for 2 channel values" in text and "- **web**: 2,006.00 in 2001 → 2,007.00 in 2002" in text

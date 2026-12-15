"""Phase 6: fewer model calls, a stable prompt prefix, concurrent candidates, daily quota handling."""
import threading
from types import SimpleNamespace

import httpx
import pytest

from app.guardrails.errors import GuardrailError


def _response(status: int, quota_id: str = "", body=None):
    payload = body if body is not None else {"error": {"details": [{"violations": [
        {"quotaId": quota_id, "quotaValue": "500"}]}]}}
    return httpx.Response(status, json=payload, request=httpx.Request("POST", "https://example.invalid/m:generate"))


# ---- a used-up daily quota is not "busy" -------------------------------------------------------
@pytest.mark.parametrize("quota, code", [
    ("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "llm_quota_exhausted"),
    ("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "llm_busy"),
    ("", "llm_busy"),
])
def test_quota_errors(quota, code):
    from app.llm import _quota_error
    assert _quota_error("gemini", _response(429, quota)).code == code


def test_quota_exhausted_is_a_service_error_with_a_plain_message():
    from app import graph
    from app.guardrails.errors import public_message
    assert "llm_quota_exhausted" in graph.SERVICE_ERRORS and "llm_quota_exhausted" in graph.NON_REPAIRABLE
    assert "daily" in public_message("llm_quota_exhausted")


def test_benchmark_stops_at_once_when_the_daily_quota_is_used_up():
    from scripts import golden
    sleeps = []
    calls = []

    def runner(item, provider):
        calls.append(item["id"])
        return {"id": item["id"], "category": "simple", "question": item["question"], "passed": False,
                "error_code": "llm_quota_exhausted", "outcome": "not_run"}
    row = golden.run_case_with_retries({"id": "A", "question": "q"}, runner=runner, sleep=sleeps.append)
    assert row["attempts"] == 1 and sleeps == []  # no pointless retries
    report = golden.run_golden(path=None, runner=runner, sleep=sleeps.append, verbose=False,
                               ids={"GS01", "GS02", "GS03"})
    assert report["meta"]["stopped_early"] and calls[1:] == ["GS01"]
    assert [r["outcome"] for r in report["results"]] == ["not_run"] * 3


# ---- verified questions cost no model call ---------------------------------------------------
def test_a_verified_question_is_in_scope_without_a_model_call(monkeypatch):
    from app import classifier
    from app.semantic_layer import ExampleSpec

    def no_model(*a, **k):
        raise AssertionError("no classification call for a verified question")
    monkeypatch.setattr(classifier, "_classify_with_llm", no_model)
    monkeypatch.setattr("app.example_bank._examples", lambda: [ExampleSpec("Orders per courier in 2024", "SELECT 2024")])
    assert classifier.classify("Orders per courier in 2023").label == "in_scope"
    # The safety guard still comes first.
    assert classifier.classify("Delete all orders per courier in 2023").label == "unsupported"


# ---- one call classifies and plans ---------------------------------------------------------------
@pytest.fixture(scope="module")
def tpcds():
    import os
    import yaml
    from app.semantic_layer import parse
    with open(os.path.join(os.path.dirname(__file__), "..", "semantic", "tpcds.yaml")) as f:
        return parse(yaml.safe_load(f)).model


def test_merged_call_returns_the_governed_plan(monkeypatch, tpcds):
    from app import classifier, llm
    seen = {}

    def fake(prompt, schema, system=None, purpose="", max_tokens=None):
        seen.update(prompt=prompt, schema=schema, max_tokens=max_tokens)
        return schema.model_validate({"label": "in_scope", "plan": {
            "model": {"compilable": True, "measures": ["revenue"], "group_by": ["category"]}}})
    monkeypatch.setattr(llm, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(llm, "generate_structured", fake)
    governed = {"model": tpcds, "context": "MEASURES (pick by id): ...",
                "previous": {"question": "Revenue by year", "plan": {"measures": ["revenue"]}}}
    c = classifier._classify_with_llm("Revenue by category", ["store_sales"], [], "schema here", governed)
    assert c.label == "in_scope" and c.plan.model.measures == ["revenue"]
    assert seen["max_tokens"] >= 1024 and "PREVIOUS QUESTION AND PLAN" in seen["prompt"]
    assert seen["prompt"].index("MEASURES (pick by id)") < seen["prompt"].index("schema here")
    with pytest.raises(Exception):  # the governed ids are enforced in the schema
        seen["schema"].model_validate({"label": "in_scope", "plan": {"model": {"measures": ["made_up"]}}})


def test_retrieve_compiles_a_merged_plan(monkeypatch, tpcds):
    """The plan from the merged call keeps its governed part (it used to be rebuilt without it)."""
    from app import graph
    from app.query_planning import _governed_type
    plan = _governed_type(tpcds)(model={"compilable": True, "measures": ["revenue"]}).model_dump()
    rebuilt = graph.query_planning_type(tpcds).model_validate(plan)
    assert rebuilt.model is not None and rebuilt.model.measures == ["revenue"]


# ---- a prompt prefix that does not change ----------------------------------------------------------
def test_planner_prompts_share_a_long_fixed_prefix(monkeypatch, tpcds):
    from app import llm, query_planning
    prompts = []

    def fake(prompt, schema, system=None, purpose="", max_tokens=None):
        prompts.append(prompt)
        return schema()
    monkeypatch.setattr(llm, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(llm, "generate_structured", fake)
    notes = "DATASET NOTES:\n- Today, for this data, is 2003-01-02.\n\n"
    catalog = "MEASURES (pick by id):\n" + "- m: d\n" * 200
    for question, tables in (("Revenue by year", "TABLE store_sales"), ("Returns by reason", "TABLE web_returns")):
        query_planning.plan_question(question, notes + tables, model=tpcds, model_context=catalog)
    a, b = prompts
    shared = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
    assert shared >= len(catalog) + len(notes)


def test_schema_context_opens_with_the_dataset_notes(monkeypatch):
    from app import graph
    monkeypatch.setattr(graph, "get_layer", lambda: SimpleNamespace(prompt_notes=lambda: "- Today is 2003-01-02."))
    assert graph._with_notes("TABLE x").startswith("DATASET NOTES:\n- Today is 2003-01-02.\n\nTABLE x")
    monkeypatch.setattr(graph, "get_layer", lambda: SimpleNamespace(prompt_notes=lambda: ""))
    assert graph._with_notes("TABLE x") == "TABLE x"


def test_cached_prompt_tokens_are_recorded(monkeypatch):
    from app import llm
    from app.trace import end_trace, start_trace
    body = {"candidates": [{"content": {"parts": [{"text": "SELECT 1"}]}}],
            "usageMetadata": {"promptTokenCount": 1500, "candidatesTokenCount": 9, "cachedContentTokenCount": 1024}}
    monkeypatch.setattr(llm, "_http", lambda: SimpleNamespace(post=lambda *a, **k: _response(200, body=body)))
    monkeypatch.setattr(llm, "_google_key", lambda settings: "test-key")
    trace = start_trace(None)
    try:
        text, prompt, output = llm._gemini_call("https://example.invalid", "m", "sys", "user", None, None, None, 5.0)
        assert (text, prompt, output) == ("SELECT 1", 1500, 9) and trace.llm_cached_tokens == 1024
        assert trace.as_dict()["llm_cached_tokens"] == 1024
    finally:
        end_trace(trace.request_id)


# ---- candidates are written at the same time --------------------------------------------------------
def test_model_written_candidates_are_requested_concurrently(monkeypatch):
    from app import graph
    both_waiting = threading.Barrier(2, timeout=5)

    def fake(question, ctx, history=None, variant=0):
        both_waiting.wait()  # raises if the two calls were made one after the other
        return f"SELECT {variant}"
    monkeypatch.setattr(graph, "generate_sql_with_llm", fake)
    monkeypatch.setattr(graph, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(SQL_CANDIDATES=2))
    out = graph.node_generate({"question": "q"})
    assert out["sql"] == "SELECT 0" and out["alternatives"] == [{"sql": "SELECT 1", "source": "generated"}]


def test_a_failed_first_candidate_fails_generation_as_before(monkeypatch):
    from app import graph

    def fake(question, ctx, history=None, variant=0):
        if variant == 0:
            raise GuardrailError("llm_timeout", "slow")
        return "SELECT 1"
    monkeypatch.setattr(graph, "generate_sql_with_llm", fake)
    monkeypatch.setattr(graph, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(SQL_CANDIDATES=2))
    out = graph.node_generate({"question": "q"})
    assert out["error_code"] == "llm_timeout" and out["fatal"]

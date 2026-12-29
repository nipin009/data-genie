import os

import pytest

from scripts.run_benchmark import compare_results


def test_result_comparison_checks_values_duplicates_and_order():
    actual = {"columns": ["name"], "rows": [{"name": "a"}, {"name": "b"}, {"name": "a"}]}
    reordered = {"columns": ["name"], "rows": [{"name": "b"}, {"name": "a"}, {"name": "a"}]}
    assert compare_results(actual, reordered)
    assert not compare_results(actual, reordered, ordered=True)
    assert not compare_results(actual, {"columns": ["name"], "rows": [{"name": "a"}, {"name": "b"}]})
    assert not compare_results(actual, {**actual, "truncated": True})
    assert not compare_results(actual, {**actual, "columns": ["other"]})


def test_golden_results_match_ignores_column_names_and_extra_columns():
    from decimal import Decimal
    from scripts.golden import results_match
    expected = {"columns": ["category_name", "total_revenue"],
                "rows": [{"category_name": "Beauty", "total_revenue": 372644.018},
                         {"category_name": "Toys", "total_revenue": 100.0}]}
    actual = {"columns": ["category_id", "category", "revenue"],
              "rows": [{"category_id": 2, "category": "toys", "revenue": Decimal("100.00")},
                       {"category_id": 1, "category": "Beauty", "revenue": 372644.02}]}
    assert results_match(actual, expected)
    assert not results_match(actual, expected, ordered=True)  # order differs


def test_golden_results_match_rejects_wrong_values_and_counts():
    from scripts.golden import results_match
    expected = {"columns": ["n"], "rows": [{"n": 116}]}
    assert not results_match({"columns": ["orders"], "rows": [{"orders": 117}]}, expected)
    assert not results_match({"columns": ["orders"], "rows": [{"orders": 116}, {"orders": 1}]}, expected)
    assert results_match({"columns": ["orders"], "rows": [{"orders": 116.0}]}, expected)


def test_golden_month_and_timestamp_values_normalize():
    from scripts.golden import results_match
    expected = {"columns": ["month", "n"], "rows": [{"month": "2025-01-01T00:00:00+00:00", "n": 3}]}
    assert results_match({"columns": ["m", "c"], "rows": [{"m": "2025-01", "c": 3}]}, expected)


# ---- golden harness: outcomes, retries, resume (quota errors are not wrong answers) ----

def test_golden_service_errors_match_the_workflow():
    from app.graph import SERVICE_ERRORS as workflow_errors
    from scripts.golden import SERVICE_ERRORS
    assert SERVICE_ERRORS == workflow_errors


def test_golden_outcomes_separate_quota_errors_from_wrong_answers():
    from scripts.golden import outcome_of
    assert outcome_of({"error_code": "llm_busy"}, correct=False) == "not_run"
    assert outcome_of({"error_code": "llm_unavailable", "sql": ""}, correct=False) == "not_run"
    assert outcome_of({"sql": "SELECT 1"}, correct=True) == "correct"
    assert outcome_of({"sql": "SELECT 1", "error_code": None}, correct=False) == "wrong_executed"
    assert outcome_of({"sql": "", "classification": "ambiguous"}, correct=False) == "no_answer"
    assert outcome_of({"sql": "SELECT 1", "error_code": "validation_failed"}, correct=False) == "no_answer"
    # A follow-up whose earlier turn hit the quota did not really run.
    assert outcome_of({"sql": "SELECT 1"}, correct=False, history_errors=[None, "llm_busy"]) == "not_run"


def test_golden_analytical_match_tolerates_one_null_group():
    from scripts.golden import analytical_match, results_match
    expected = {"columns": ["type", "n"], "rows": [{"type": "condo", "n": 3}, {"type": "flat", "n": 2}]}
    with_null = {"columns": ["t", "c"], "rows": [{"t": "condo", "c": 3}, {"t": "flat", "c": 2}, {"t": None, "c": 9}]}
    assert not results_match(with_null, expected)
    assert analytical_match(with_null, expected)
    assert analytical_match(expected, with_null)  # either side may carry the NULL group
    wrong = {"columns": ["t", "c"], "rows": [{"t": "condo", "c": 4}, {"t": "flat", "c": 2}, {"t": None, "c": 9}]}
    assert not analytical_match(wrong, expected)
    two_nulls = {"columns": ["t", "c"], "rows": [{"t": "condo", "c": 3}, {"t": "flat", "c": 2},
                                                 {"t": None, "c": 9}, {"t": "x", "c": None}]}
    assert not analytical_match(two_nulls, expected)


def _summary_rows():
    return [
        {"id": "A", "category": "simple", "passed": True, "analytical_pass": True, "outcome": "correct",
         "latency_s": 2.0, "llm_calls": 3, "llm_tokens": 100},
        {"id": "B", "category": "join", "passed": False, "analytical_pass": False, "outcome": "wrong_executed",
         "latency_s": 4.0, "llm_calls": 3, "llm_tokens": 100, "sql": "SELECT 1"},
        {"id": "C", "category": "time", "passed": False, "analytical_pass": False, "outcome": "not_run",
         "error_code": "llm_busy", "latency_s": 0.01, "llm_calls": 0, "llm_tokens": 0},
    ]


def test_golden_summary_scores_only_cases_that_ran():
    from scripts.golden import summarize
    s = summarize(_summary_rows())
    assert s["total"] == 3 and s["ran"] == 2 and s["complete"] is False
    assert s["answerable_accuracy"] == 0.5  # C is excluded, not counted as a failure
    assert s["wrong_executed_rate"] == 0.5
    assert s["outcomes"] == {"correct": 1, "wrong_executed": 1, "no_answer": 0, "not_run": 1}
    assert s["by_category"]["time"] is None
    assert s["p50_latency_s"] == 4.0  # the 10 ms quota failure does not drag latency down


def test_golden_summary_infers_outcomes_for_old_result_files():
    from scripts.golden import row_outcome
    assert row_outcome({"passed": False, "error_code": "llm_unavailable"}) == "not_run"
    assert row_outcome({"passed": False, "error": "boom"}) == "not_run"
    assert row_outcome({"passed": True}) == "correct"
    assert row_outcome({"passed": False, "sql": "SELECT 1"}) == "wrong_executed"


def test_golden_retries_service_errors_then_records_not_run(monkeypatch):
    from scripts import golden
    resets = []
    monkeypatch.setattr("app.llm.reset_breakers", lambda: resets.append(1))
    calls, waits = [], []
    answers = [{"outcome": "not_run", "error_code": "llm_busy"}, {"outcome": "correct", "passed": True}]

    def runner(item, provider):
        calls.append(item["id"])
        return dict(answers[len(calls) - 1])

    row = golden.run_case_with_retries({"id": "X", "question": "q"}, retries=3, backoff_s=10,
                                       sleep=waits.append, runner=runner)
    assert row["outcome"] == "correct" and row["attempts"] == 2
    assert waits == [10] and len(resets) == 1

    waits.clear()
    row = golden.run_case_with_retries({"id": "Y", "question": "q"}, retries=2, backoff_s=10, sleep=waits.append,
                                       runner=lambda item, p: {"outcome": "not_run", "error_code": "llm_busy"})
    assert row["outcome"] == "not_run" and row["attempts"] == 3 and waits == [10, 20]


def test_golden_exception_is_not_run_not_a_crash(monkeypatch):
    from scripts import golden
    monkeypatch.setattr("app.llm.reset_breakers", lambda: None)

    def boom(item, provider):
        raise RuntimeError("db down")
    row = golden.run_case_with_retries({"id": "Z", "question": "q", "category": "simple"}, retries=0,
                                       sleep=lambda s: None, runner=boom)
    assert row["outcome"] == "not_run" and "db down" in row["error"]


def _cases(n):
    return [{"id": f"C{i}", "category": "simple", "question": f"q{i}", "reference_sql": "SELECT 1"}
            for i in range(n)]


def test_golden_run_stops_after_consecutive_not_run_and_checkpoints(monkeypatch):
    from scripts import golden
    monkeypatch.setattr(golden, "load", lambda path=None: _cases(6))
    monkeypatch.setattr("app.llm.reset_breakers", lambda: None)
    ran, checkpoints = [], []

    def runner(item, provider):
        ran.append(item["id"])
        if item["id"] == "C0":
            return {**item, "outcome": "correct", "passed": True, "analytical_pass": True,
                    "latency_s": 1.0, "llm_calls": 2, "llm_tokens": 10}
        return {**item, "outcome": "not_run", "error_code": "llm_busy", "passed": False,
                "latency_s": 0.0, "llm_calls": 0, "llm_tokens": 0}

    report = golden.run_golden(retries=0, stop_after_not_run=2, sleep=lambda s: None, runner=runner,
                               checkpoint=checkpoints.append, verbose=False, provider="gemini")
    assert ran == ["C0", "C1", "C2"]  # stopped after two in a row; C3-C5 never called
    assert [r["id"] for r in report["results"]] == [f"C{i}" for i in range(6)]
    assert report["summary"]["complete"] is False and report["summary"]["ran"] == 1
    assert report["meta"]["stopped_early"] is True
    assert len(checkpoints) == 3  # one per case actually attempted


def test_golden_resume_keeps_finished_cases_and_reruns_the_rest(monkeypatch, tmp_path):
    import json
    from scripts import golden
    monkeypatch.setattr(golden, "load", lambda path=None: _cases(3))
    done = {"id": "C0", "category": "simple", "question": "q0", "outcome": "correct", "passed": True,
            "latency_s": 1.0, "llm_calls": 2, "llm_tokens": 5}
    skipped = {"id": "C1", "category": "simple", "question": "q1", "outcome": "not_run", "passed": False,
               "latency_s": 0.0, "llm_calls": 0, "llm_tokens": 0}
    path = tmp_path / "golden.json"
    path.write_text(json.dumps({"meta": {"provider": "gemini"}, "results": [done, skipped]}))

    previous = golden.load_previous(str(path), "gemini")
    assert set(previous) == {"C0"}
    assert golden.load_previous(str(path), "ollama") == {}  # never mix providers
    path.write_text(json.dumps({"results": [done]}))  # pre-metadata file
    assert golden.load_previous(str(path), "gemini") == {}

    ran = []

    def runner(item, provider):
        ran.append(item["id"])
        return {**item, "outcome": "correct", "passed": True, "latency_s": 1.0, "llm_calls": 1, "llm_tokens": 1}
    report = golden.run_golden(previous=previous, runner=runner, verbose=False, provider="gemini")
    assert ran == ["C1", "C2"]
    assert report["summary"]["complete"] is True and report["summary"]["ran"] == 3


def test_golden_prepare_environment_disables_caches_and_paces_gemini(monkeypatch):
    from app.config import get_settings
    from scripts.golden import prepare_environment
    for key in ("SQL_CACHE_SIZE", "RESULT_CACHE_SIZE", "GEMINI_REQUESTS_PER_MINUTE"):
        # setenv first so teardown restores each key, even ones prepare_environment writes.
        monkeypatch.setenv(key, "1")
        monkeypatch.delenv(key)
    monkeypatch.setenv("GEMINI_REQUESTS_PER_MINUTE", "0")
    try:
        prepare_environment("gemini")
        s = get_settings()
        assert s.SQL_CACHE_SIZE == 0 and s.RESULT_CACHE_SIZE == 0
        assert s.GEMINI_REQUESTS_PER_MINUTE == 12
        monkeypatch.setenv("GEMINI_REQUESTS_PER_MINUTE", "14")
        prepare_environment("gemini")
        assert get_settings().GEMINI_REQUESTS_PER_MINUTE == 14  # an explicit setting is kept
    finally:
        get_settings.cache_clear()


def test_compare_runs_mcnemar_and_pairing():
    from scripts.compare_runs import compare, mcnemar_exact
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(5, 5) == 1.0
    assert mcnemar_exact(16, 0) < 0.001
    before = {"results": [{"id": "A", "outcome": "correct"}, {"id": "B", "outcome": "wrong_executed"},
                          {"id": "C", "outcome": "not_run"}]}
    after = {"results": [{"id": "A", "outcome": "correct"}, {"id": "B", "outcome": "correct"},
                         {"id": "C", "outcome": "correct"}]}
    r = compare(before, after)
    assert r["paired_cases"] == 2 and r["fixed"] == ["B"] and r["broken"] == []
    assert r["unpaired"] == ["C"]


def _yaml(path):
    import os
    import yaml
    with open(os.path.join(os.path.dirname(__file__), "..", path)) as f:
        return yaml.safe_load(f)


def test_every_golden_category_is_scored():
    from scripts.golden import ANSWERABLE, DECLINED
    for path in ("benchmark/golden.yaml", "benchmark/golden_demo.yaml"):
        for case in _yaml(path)["questions"]:
            assert case["category"] in ANSWERABLE | DECLINED | {"ambiguous"}, (path, case["id"])
            # Answerable cases need a reference; the others an expected route.
            assert case.get("reference_sql") or case.get("expect_class"), (path, case["id"])


def test_golden_questions_are_not_semantic_layer_examples(monkeypatch):
    """Examples teach patterns; they must not be the answer key.

    No example may be close to a golden question (skeleton similarity, years,
    numbers and months masked), and no golden question may get a trusted answer.
    """
    import math

    from app.example_bank import _content, skeleton, trusted_answer
    from app.semantic_layer import ExampleSpec

    def sim(a, b):
        x, y = set(_content(skeleton(a))), set(_content(skeleton(b)))
        return len(x & y) / math.sqrt(len(x) * len(y)) if x and y else 0.0
    for golden, layer in (("benchmark/golden.yaml", "semantic/tpcds.yaml"),
                          ("benchmark/golden_nyc.yaml", "semantic/nyc.yaml"),
                          ("benchmark/golden_demo.yaml", "semantic/default.yaml")):
        bank = layer.replace(".yaml", ".examples.yaml")  # verified examples added from feedback
        raw = (_yaml(layer).get("examples") or []) + ((_yaml(bank).get("examples") or []) if os.path.exists(bank) else [])
        examples = [ExampleSpec(e["question"], e["sql"]) for e in raw]
        monkeypatch.setattr("app.example_bank._examples", lambda examples=examples: examples)
        for case in _yaml(golden)["questions"]:
            for example in examples:
                assert sim(case["question"], example.question) < 0.75, (golden, case["id"], example.question)
            assert trusted_answer(case["question"]) is None, (golden, case["id"])


def test_golden_rows_record_answer_source_and_candidate_agreement(monkeypatch):
    from scripts import golden
    monkeypatch.setattr("app.graph.run_question", lambda q, history=None, provider=None: {
        "classification": "in_scope", "sql": "SELECT 1", "row_count": 1, "answer_source": "compiled",
        "consensus": {"agree": False}, "trace": {"llm_calls": 3}})
    row = golden.run_case({"id": "X", "category": "simple", "question": "q"})
    assert row["answer_source"] == "compiled" and row["candidates_agree"] is False
    rows = _summary_rows()
    rows[0].update(answer_source="compiled", candidates_agree=True)
    rows[1].update(answer_source="generated", candidates_agree=False)
    s = golden.summarize(rows)
    assert s["answer_sources"] == {"compiled": 1, "generated": 1}
    assert s["candidates"]["agree"] == {"cases": 1, "correct": 1}
    assert s["candidates"]["disagree"] == {"cases": 1, "correct": 0}


# ---- everyday-worded questions (benchmark/everyday_nyc.yaml) ----------------------------------------
def _result(*rows, cols=("name", "n")):
    return {"columns": list(cols), "rows": [dict(zip(cols, r)) for r in rows], "truncated": False}


@pytest.mark.parametrize("rule, answer, reference, correct", [
    ("top", _result(("Bronx", 9), ("Queens", 5)), _result(("Bronx",), cols=("b",)), True),
    ("top", _result(("Queens", 5), ("Bronx", 9)), _result(("Bronx",), cols=("b",)), False),
    # Two numbers to compare, side by side or one per row, rounded or not.
    ("values", _result(("a", 73.53), ("b", 10)), _result((73.5292, 10)), True),
    ("values", _result(("a", 74.9), ("b", 10)), _result((73.5292, 10)), False),
    ("values", _result(*[(str(i), i) for i in range(100)]), _result((5,), cols=("n",)), False),
    ("values", _result(), _result((5,), cols=("n",)), False),
])
def test_everyday_scoring_rules(rule, answer, reference, correct):
    from scripts.golden import matches
    assert matches({"match": rule}, answer, reference) is correct


def test_everyday_questions_are_well_formed_and_kept_apart_from_the_layer():
    questions = _yaml("benchmark/everyday_nyc.yaml")["questions"]
    assert len(questions) == 40 and len({q["id"] for q in questions}) == 40
    assert {q["split"] for q in questions} == {"dev", "heldout"}
    layer = _yaml("semantic/nyc.yaml")
    examples = {e["question"].lower() for e in layer.get("examples") or []}
    for q in questions:
        assert q["reference_sql"] and q.get("match", "rows") in ("rows", "top", "values"), q["id"]
        assert q["question"].lower() not in examples


def test_request_cap_ends_a_run_like_a_used_up_quota(monkeypatch):
    from app import llm
    from app.guardrails.errors import GuardrailError
    from scripts.run_benchmark import cap_requests
    monkeypatch.setattr(llm, "_CALLERS", {"gemini": lambda *a: "ok"})
    used = cap_requests(2)
    assert [llm._CALLERS["gemini"](), llm._CALLERS["gemini"]()] == ["ok", "ok"]
    with pytest.raises(GuardrailError) as stopped:
        llm._CALLERS["gemini"]()
    assert stopped.value.code == "llm_quota_exhausted" and used["n"] == 2

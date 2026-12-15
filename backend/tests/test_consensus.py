"""Phase 3: several SQL candidates, result comparison, selection and the other reading."""
from types import SimpleNamespace

import pytest

from app.consensus import Candidate, agree, describe_difference, select


def res(*rows, cols=("label", "value")):
    return {"columns": list(cols), "rows": [dict(zip(cols, r)) for r in rows], "truncated": False}


A = res(("Books", 10.0), ("Music", 5.0))
A_WITH_ID = res((1, "Books", 10.0), (2, "Music", 5.0), cols=("id", "name", "total"))
B = res(("Books", 12.0), ("Music", 5.0))
EMPTY = res()


# ---- comparing and selecting -------------------------------------------------------------
def test_results_agree_whatever_the_column_names_or_an_extra_id_column():
    assert agree(A, A_WITH_ID) and agree(A_WITH_ID, A)
    assert not agree(A, B)
    assert not agree({**A, "truncated": True}, A)  # a cut-off result proves nothing


@pytest.mark.parametrize("candidates, chosen, agreed", [
    # Agreement: the higher-priority source answers.
    ([Candidate("g", "generated", A), Candidate("c", "compiled", A_WITH_ID)], 1, True),
    # One against one: governed SQL beats model-written SQL.
    ([Candidate("c", "compiled", A), Candidate("g", "generated", B)], 0, False),
    ([Candidate("g", "generated", B), Candidate("c", "compiled", A)], 1, False),
    # Two model-written readings: a non-empty result beats an empty one, else the first.
    ([Candidate("g1", "generated", EMPTY), Candidate("g2", "generated", A)], 1, False),
    ([Candidate("g1", "generated", A), Candidate("g2", "generated", B)], 0, False),
    # A majority beats priority.
    ([Candidate("c", "compiled", B), Candidate("g1", "generated", A), Candidate("g2", "generated", A)], 1, False),
    # Only one ran: nothing to compare.
    ([Candidate("c", "compiled", None, error="boom"), Candidate("g", "generated", A)], 1, None),
    ([Candidate("c", "compiled", A)], 0, None),
])
def test_selection(candidates, chosen, agreed):
    sel = select(candidates)
    assert (sel.chosen, sel.agree) == (chosen, agreed)


def test_nothing_ran_selects_the_first():
    assert select([Candidate("x", "generated", None, error="e")]).chosen == 0


# ---- the other reading ----------------------------------------------------------------
STORE = "SELECT SUM(ss.ss_ext_sales_price) FROM store_sales ss JOIN date_dim d ON d.d_date_sk = ss.ss_sold_date_sk WHERE d.d_year = 2002"
ALL = ("SELECT SUM(x) FROM (SELECT ss_ext_sales_price AS x FROM store_sales UNION ALL "
       "SELECT cs_ext_sales_price FROM catalog_sales UNION ALL SELECT ws_ext_sales_price FROM web_sales) t")
FACTS = ["store_sales", "catalog_sales", "web_sales"]


def test_difference_names_channels_and_filters():
    text = describe_difference(STORE, ALL, FACTS)
    assert "uses catalog sales, store sales and web sales instead of store sales" in text
    assert "has no filter d_year = 2002" in text
    assert "filters on d_year = 2002" in describe_difference(ALL, STORE, FACTS)


def test_difference_names_grouping_and_row_limits():
    a = "SELECT i_category, SUM(v) FROM t GROUP BY i_category ORDER BY 2 DESC LIMIT 5"
    b = "SELECT i_brand, SUM(v) FROM t GROUP BY i_brand ORDER BY 2 DESC LIMIT 10"
    text = describe_difference(a, b)
    assert "groups by i_brand" in text and "keeps 10 rows" in text


def test_no_visible_difference_is_empty():
    assert describe_difference(STORE, STORE, FACTS) == ""
    assert describe_difference("SELEC nonsense", STORE, FACTS) == ""
    # Grouping by an extra key next to the name is not another reading.
    assert describe_difference("SELECT n, SUM(v) FROM t GROUP BY n",
                               "SELECT n, SUM(v) FROM t GROUP BY c_customer_sk, n") == ""


# ---- generating candidates ---------------------------------------------------------------
@pytest.fixture
def graph_llm(monkeypatch):
    from app import graph
    calls = []

    def fake(question, ctx, history=None, variant=0):
        calls.append(variant)
        return {0: "SELECT 1", 1: "SELECT 2", 2: "SELECT 3"}[variant]  # by prompt, not call order (concurrent)
    monkeypatch.setattr(graph, "generate_sql_with_llm", fake)
    monkeypatch.setattr(graph, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(SQL_CANDIDATES=2))
    return graph, calls


def test_compiled_sql_is_cross_checked_by_one_model_query(graph_llm):
    graph, calls = graph_llm
    out = graph.node_generate({"question": "q", "compiled_sql": "SELECT 9"})
    assert out["sql"] == "SELECT 9" and out["sql_source"] == "compiled"
    assert out["alternatives"] == [{"sql": "SELECT 1", "source": "generated"}] and calls == [0]


def test_model_sql_gets_an_independently_prompted_second_candidate(graph_llm):
    graph, calls = graph_llm
    out = graph.node_generate({"question": "q"})
    assert out["sql"] == "SELECT 1" and out["alternatives"] == [{"sql": "SELECT 2", "source": "generated"}]
    assert sorted(calls) == [0, 1]  # the second call carries the variant note; both run at once


def test_verified_answers_and_single_candidate_mode_add_no_calls(graph_llm, monkeypatch):
    graph, calls = graph_llm
    assert graph.node_generate({"question": "q", "trusted_sql": "SELECT 7"})["alternatives"] == []
    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(SQL_CANDIDATES=1))
    assert graph.node_generate({"question": "q", "compiled_sql": "SELECT 9"})["alternatives"] == []
    assert calls == []


def test_a_failed_or_duplicate_alternative_leaves_the_first_candidate(monkeypatch):
    from app import graph
    from app.guardrails.errors import GuardrailError
    monkeypatch.setattr(graph, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(SQL_CANDIDATES=3))

    def busy(*a, **k):
        raise GuardrailError("llm_busy", "busy")
    monkeypatch.setattr(graph, "generate_sql_with_llm", busy)
    out = graph.node_generate({"question": "q", "compiled_sql": "SELECT 9"})
    assert out["sql"] == "SELECT 9" and out["alternatives"] == [] and not out.get("error_code")
    monkeypatch.setattr(graph, "generate_sql_with_llm", lambda *a, **k: "select   9")
    assert graph.node_generate({"question": "q", "compiled_sql": "SELECT 9"})["alternatives"] == []


# ---- validation: swap instead of repair --------------------------------------------------
def _checks(graph, monkeypatch, verdicts):
    monkeypatch.setattr(graph, "_check", lambda sql, state: verdicts[sql])


def test_a_failing_first_candidate_is_replaced_without_a_repair_call(monkeypatch):
    from app import graph
    _checks(graph, monkeypatch, {
        "BAD": {"validation_error": "no such column", "error_code": "unknown_column"},
        "ALT1": {"validation_error": "fan trap", "error_code": "semantic_fanout"},
        "ALT2": {"validation_error": None, "error_code": None, "sql": "ALT2", "warnings": []},
    })
    state = {"sql": "BAD", "sql_source": "compiled",
             "alternatives": [{"sql": "ALT1", "source": "generated"}, {"sql": "ALT2", "source": "generated"}]}
    out = graph.node_validate(state)
    assert out["sql"] == "ALT2" and out["sql_source"] == "generated" and out["alternatives"] == []
    assert graph.route_after_validate({**state, **out}) == "execute"


@pytest.mark.parametrize("code", ["sensitive_column", "write_not_allowed", "schema_not_allowed"])
def test_a_refused_first_candidate_is_never_answered_by_another(monkeypatch, code):
    from app import graph
    _checks(graph, monkeypatch, {"BAD": {"validation_error": "refused", "error_code": code},
                                 "ALT": {"validation_error": None, "error_code": None, "sql": "ALT"}})
    out = graph.node_validate({"sql": "BAD", "alternatives": [{"sql": "ALT", "source": "generated"}]})
    assert out["error_code"] == code


# ---- execution: run side by side, pick, report ------------------------------------------
def _runs(graph, monkeypatch, results):
    def run(sql, state, optional=False):
        value = results[sql]
        return (None, value) if "error_code" in value else (value, None)
    monkeypatch.setattr(graph, "_run_sql", run)
    monkeypatch.setattr(graph, "_check", lambda sql, state: {"validation_error": None, "sql": sql, "warnings": []})
    monkeypatch.setattr(graph, "summarize_with_llm", lambda *a, **k: "answer")


def _execute(graph, sql="FIRST", source="compiled", alternatives=("ALT",)):
    return graph.node_execute({"question": "revenue by category", "sql": sql, "sql_source": source,
                               "alternatives": [{"sql": s, "source": "generated"} for s in alternatives]})


def test_agreeing_candidates_keep_the_first_and_say_so(monkeypatch):
    from app import graph
    _runs(graph, monkeypatch, {"FIRST": A, "ALT": A_WITH_ID})
    out = _execute(graph)
    assert out["rows"] == A["rows"] and out["consensus"]["agree"] is True
    assert out["consensus"]["candidates"] == 2 and out["consensus"]["alternative"] is None
    assert "sql" not in out or out["sql"] == "FIRST"


def test_disagreement_keeps_governed_sql_and_reports_the_other_reading(monkeypatch):
    from app import graph
    _runs(graph, monkeypatch, {STORE: A, ALL: B})
    out = _execute(graph, sql=STORE, alternatives=(ALL,))
    assert out["rows"] == A["rows"] and out["consensus"]["agree"] is False
    other = out["consensus"]["alternative"]
    assert other["source"] == "generated" and other["row_count"] == 2 and other["sql"] == ALL


def test_an_alternative_answers_when_the_first_fails_to_run(monkeypatch):
    from app import graph
    _runs(graph, monkeypatch, {"FIRST": {"validation_error": "boom", "error_code": "execution_error"}, "ALT": A})
    out = _execute(graph)
    assert out["sql"] == "ALT" and out["sql_source"] == "generated" and out["rows"] == A["rows"]
    assert out["consensus"]["candidates"] == 1 and out["consensus"]["agree"] is None


def test_a_refused_first_query_is_not_answered_by_an_alternative(monkeypatch):
    from app import graph
    _runs(graph, monkeypatch, {"FIRST": {"validation_error": "no", "error_code": "sensitive_output"}, "ALT": A})
    assert _execute(graph)["error_code"] == "sensitive_output"


def test_cached_or_repaired_sql_runs_alone(monkeypatch):
    from app import graph
    _runs(graph, monkeypatch, {"FIRST": A, "ALT": B})
    for extra in ({"cached": True}, {"retry_count": 1}):
        out = graph.node_execute({"question": "q", "sql": "FIRST", "sql_source": "generated",
                                  "alternatives": [{"sql": "ALT", "source": "generated"}], **extra})
        assert out["rows"] == A["rows"] and "consensus" not in out


def test_result_reports_the_source_of_the_sql_that_ran():
    from app import graph
    from app.trace import end_trace, start_trace
    trace = start_trace(None)
    try:
        swapped = graph._result({"question": "q", "sql": "ALT", "compiled_sql": "FIRST", "sql_source": "generated",
                                 "governed_plan": {"m": 1}, "consensus": {"agree": None}}, trace)
    finally:
        end_trace(trace.request_id)
    assert swapped["answer_source"] == "generated" and swapped["governed_plan"] is None
    assert swapped["consensus"] == {"agree": None}


# ---- database: cross-checks never wait for a query slot -----------------------------------
def test_optional_query_does_not_wait_for_a_slot(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from app import db
    from app.guardrails.errors import GuardrailError
    engine = create_engine(f"sqlite:///{tmp_path / 'slots.db'}")
    slots = db._slots()
    taken = 0
    while slots.acquire(blocking=False):
        taken += 1
    try:
        with pytest.raises(GuardrailError) as err:
            db.execute_readonly_sql("SELECT 1 AS x", engine=engine, wait_for_slot=False)
        assert err.value.code == "db_busy"
    finally:
        for _ in range(taken):
            slots.release()
    assert db.execute_readonly_sql("SELECT 1 AS x", engine=engine, wait_for_slot=False)["rows"] == [{"x": 1}]

"""Phase 4: checks after execution, assumptions and confidence."""
import pytest

from app.answer_checks import assumptions, confidence, diagnose_empty, is_empty, result_checks


# ---- empty results ---------------------------------------------------------------------------
def test_null_totals_count_as_empty():
    assert is_empty([]) and is_empty([{"total": None}]) and not is_empty([{"total": 0}])


SQL = ("SELECT SUM(ss.amount) AS revenue FROM sales ss JOIN dates d ON d.id = ss.date_id "
       "JOIN items i ON i.id = ss.item_id WHERE d.year = 2010 AND i.category = 'Books' LIMIT 500")


def test_diagnosis_names_the_filter_that_empties_the_result():
    seen = []

    def run(sql):
        seen.append(sql)
        # Without the year filter there is data; without the category filter there is still none.
        return [{"revenue": 5.0}] if "2010" not in sql else [{"revenue": None}]
    found = diagnose_empty(SQL, run, {"year": "year"})
    assert found == ["No data matches year = 2010; without that filter there would be a result."]
    assert len(seen) == 2 and all("LIMIT 500" in s for s in seen)  # each trial stays bounded


def test_diagnosis_skips_filters_it_could_not_check_and_bad_sql():
    assert diagnose_empty(SQL, lambda sql: None) == []
    assert diagnose_empty("SELEC nonsense", lambda sql: [{"x": 1}]) == []
    # Join conditions are not filters.
    assert diagnose_empty("SELECT a FROM t JOIN u ON u.id = t.id WHERE t.x = u.y", lambda sql: [{"a": 1}]) == []


def test_diagnosis_counts_grouped_rows():
    grouped = "SELECT i.category, SUM(v) FROM t JOIN items i ON i.id = t.item_id WHERE t.year = 2010 GROUP BY i.category"
    assert diagnose_empty(grouped, lambda sql: [{"c": "a"}, {"c": "b"}]) == [
        "No data matches year = 2010; without that filter there would be 2 result rows."]


# ---- impossible values -------------------------------------------------------------------------
@pytest.mark.parametrize("columns, rows, top_n, codes", [
    (["category", "share_pct"], [{"category": "a", "share_pct": 140.0}], None, ["share_out_of_range"]),
    (["category", "share_pct"], [{"category": "a", "share_pct": 40.0}], None, []),
    (["order_count"], [{"order_count": -3}], None, ["negative_count"]),
    (["net_profit"], [{"net_profit": -3}], None, []),  # profit can be negative
    (["brand", "revenue"], [{"brand": "x", "revenue": 1}], 5, ["fewer_than_top_n"]),
    (["brand", "revenue"], [{"brand": "x", "revenue": 1}] * 5, 5, []),
    (["revenue"], [{"revenue": None}], 5, []),  # empty is diagnosed separately
])
def test_result_checks(columns, rows, top_n, codes):
    assert [c["code"] for c in result_checks(columns, rows, top_n)] == codes


# ---- assumptions -------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def tpcds():
    import os
    import yaml
    from app.semantic_layer import parse
    with open(os.path.join(os.path.dirname(__file__), "..", "semantic", "tpcds.yaml")) as f:
        return parse(yaml.safe_load(f)).model


DATE_COLUMNS = ["d_year", "d_moy", "d_qoy", "d_date"]


def test_relative_dates_name_the_as_of_date_and_the_year_read():
    out = assumptions("Total revenue last year", "2003-01-02", value_filters=[("year", "2002")],
                      sql_filters=["d_year = 2002"], date_columns=DATE_COLUMNS)
    assert out == ["Dates are relative to 2003-01-02, the latest date in this data.", "Read as year = 2002."]


def test_all_channel_measures_say_what_they_add_up(tpcds):
    out = assumptions("Revenue in 2002", plan={"measures": ["revenue"]}, model=tpcds,
                      sql_filters=["d_year = 2002"], date_columns=DATE_COLUMNS)
    assert out == ["Revenue adds up catalog sales, store sales and web sales."]


def test_no_period_means_all_dates(tpcds):
    plan = {"measures": ["store_transactions"]}
    out = assumptions("How many store transactions came from widowed customers?", plan=plan, model=tpcds,
                      date_columns=DATE_COLUMNS, value_filters=[("marital status", "W")])
    assert out == ["All dates in the data are included, since no period was named.", "Read as marital status = W."]
    # A named period, or no fact table, needs no such note.
    assert assumptions("Store transactions by month", plan=plan, model=tpcds, date_columns=DATE_COLUMNS) == []
    assert assumptions("How many customers are there?", date_columns=DATE_COLUMNS, uses_fact=False) == []


def test_values_already_in_the_question_are_not_repeated():
    out = assumptions("Revenue for Books", value_filters=[("category", "Books"), ("marital status", "W")],
                      date_columns=[], uses_fact=False)
    assert out == ["Read as marital status = W."]  # "w" inside "how"/"widowed" is not the word W


def test_inventory_and_ranking_assumptions(tpcds):
    out = assumptions("Units on hand by warehouse in 2002", plan={"measures": ["units_on_hand"], "group_by": ["warehouse"],
                      "top_n": 3}, model=tpcds, sql_filters=["d_year = 2002"], date_columns=DATE_COLUMNS)
    assert "Inventory is the average weekly total, since no single week was named." in out
    assert "Results with no warehouse are left out of the ranking." in out
    pinned = assumptions("Units on hand on 2002-12-26", plan={"measures": ["units_on_hand"], "filters": [
        {"dimension": "date", "operator": "equals", "values": ["2002-12-26"]}]}, model=tpcds,
        sql_filters=["d_date = 2002-12-26"], date_columns=DATE_COLUMNS)
    assert not any("average weekly" in a for a in pinned)


# ---- confidence --------------------------------------------------------------------------------
@pytest.mark.parametrize("source, consensus, repaired, checks, empty, level", [
    ("verified", None, False, [], False, "high"),
    ("compiled", None, False, [], False, "medium"),
    ("compiled", {"agree": True, "candidates": 2}, False, [], False, "high"),
    ("generated", {"agree": True, "candidates": 2}, False, [], False, "high"),
    ("compiled", {"agree": False, "candidates": 2}, False, [], False, "low"),
    ("generated", None, True, [], False, "medium"),
    ("generated", {"agree": True, "candidates": 2}, True, [], False, "medium"),
    ("compiled", None, False, [{"code": "share_out_of_range"}], False, "low"),
    ("compiled", None, False, [{"code": "fewer_than_top_n"}], False, "medium"),
    ("verified", None, False, [], True, "medium"),
    ("cached", None, False, [], False, "medium"),
])
def test_confidence_levels(source, consensus, repaired, checks, empty, level):
    out = confidence(source, consensus, repaired, checks, empty)
    assert out["level"] == level and out["reasons"]


# ---- workflow ---------------------------------------------------------------------------------
def test_execute_reports_checks_assumptions_and_confidence(monkeypatch):
    from app import graph
    monkeypatch.setattr(graph, "_run_sql", lambda sql, state, optional=False: (
        {"columns": ["revenue"], "rows": [{"revenue": None}], "truncated": False}, None))
    monkeypatch.setattr(graph, "_diagnose_empty", lambda state, sql: ["No data matches year = 2010; without that "
                                                                      "filter there would be a result."])
    monkeypatch.setattr(graph, "summarize_with_llm", lambda *a, **k: "the model should not summarize nothing")
    out = graph.node_execute({"question": "Revenue in 2010", "sql": "SELECT 1", "sql_source": "compiled"})
    assert out["answer"].startswith("I found no matching data") and "year = 2010" in out["answer"]
    assert out["checks"][0]["code"] == "empty_diagnosis"
    assert out["confidence"]["level"] == "medium" and isinstance(out["assumptions"], list)


def test_a_failing_diagnosis_never_costs_the_answer(monkeypatch):
    from app import graph
    import app.answer_checks as checks

    def boom(*a, **k):
        raise RuntimeError("db gone")
    monkeypatch.setattr(checks, "diagnose_empty", boom)
    assert graph._diagnose_empty({"question": "q"}, "SELECT 1") == []


# ---- API: alternative SQL obeys the SQL preview setting -----------------------------------------
@pytest.mark.parametrize("preview", [True, False])
def test_alternative_sql_follows_the_preview_setting(monkeypatch, preview):
    from types import SimpleNamespace
    from app import main
    monkeypatch.setattr(main, "get_settings", lambda: SimpleNamespace(ALLOW_SQL_PREVIEW=preview))
    consensus = {"agree": False, "alternative": {"reading": "uses web sales", "sql": "SELECT 2"}}
    shown = main._public_consensus(consensus)
    assert ("sql" in shown["alternative"]) == preview and shown["alternative"]["reading"] == "uses web sales"
    message = main._public_message({"role": "assistant", "content": "x",
                                    "metadata": {"sql": "SELECT 1", "consensus": consensus, "rows": []}})
    assert ("sql" in message["metadata"]) == preview
    assert ("sql" in message["metadata"]["consensus"]["alternative"]) == preview

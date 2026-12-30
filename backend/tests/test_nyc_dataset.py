"""The live NYC dataset: semantic layer, benchmark files and the daily refresh. Offline."""
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import pytest
import sqlglot
import yaml

from app import data_refresh, semantic_layer
from app.guardrails.fanout import check_fanout

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _yaml(path):
    with open(os.path.join(ROOT, path)) as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="module")
def layer():
    return semantic_layer.parse(_yaml("semantic/nyc.yaml"))


@pytest.fixture(scope="module")
def ddl():
    """Tables, columns and foreign keys as the loader creates them."""
    with open(os.path.join(ROOT, "scripts/load_nyc.py")) as f:
        source = re.sub(r" GENERATED ALWAYS AS .*? STORED", "", f.read())  # sqlglot cannot parse STORED
    tables, edges, keys = {}, [], {}
    for name, body in re.findall(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+) \((.*?)\);\n", source, re.S):
        table = sqlglot.parse_one(f"CREATE TABLE {name} ({body})", read="postgres")
        tables[name] = {c.name for c in table.find_all(sqlglot.exp.ColumnDef)}
        for column in table.find_all(sqlglot.exp.ColumnDef):
            if column.find(sqlglot.exp.PrimaryKeyColumnConstraint):
                keys[name] = column.name
        for line in re.split(r",(?![^(]*\))", body):
            match = re.search(r"^\s*(\w+)\s.*REFERENCES (\w+)", line, re.S)
            if match:
                edges.append((name, match.group(1), match.group(2)))
    return tables, [(t, c, p, keys[p]) for t, c, p in edges]


def test_layer_matches_the_tables_the_loader_creates(layer, ddl):
    tables, edges = ddl
    assert len(layer.tables) == 19 and layer.time.live and layer.model is not None
    for name, spec in layer.tables.items():
        assert name in tables, name
        assert set(spec.columns) <= tables[name], (name, set(spec.columns) - tables[name])
    joins = {(t, c, p) for t, c, p, _ in edges}
    for fact in layer.model.facts.values():
        for role in fact.roles.values():
            assert role.table == fact.table or (fact.table, role.column, role.table) in joins, (fact.table, role.column)


def test_reference_queries_and_examples_pass_policy_fanout_and_checks(layer, ddl):
    from app.sql_validation import validate_sql
    tables, edges = ddl
    known = {name: set(spec.columns) for name, spec in layer.tables.items()}
    golden = [(" ".join((q.get("history") or []) + [q["question"]]), q["reference_sql"])
              for q in _yaml("benchmark/golden_nyc.yaml")["questions"] if q.get("reference_sql")]
    for question, sql in golden + [(e.question, e.sql) for e in layer.examples]:
        result = validate_sql(sql, known, 500, join_edges=edges)
        assert result.ok, (question, result.code, result.error)
        assert check_fanout(result.ast, edges, {"calendar"}) is None, question
        assert not [c.name for c in layer.checks if c.violated(question, sql)], question


def test_row_counts_split_by_period_are_not_fanout():
    edges = [("requests", "day", "calendar", "day"), ("items", "order_id", "orders", "order_id")]

    def fan(sql):
        return check_fanout(sqlglot.parse_one(sql, read="postgres"), edges, {"calendar"})
    joined = "FROM requests r JOIN calendar c ON c.day = r.day"
    assert fan(f"SELECT SUM(CASE WHEN c.year = 2025 THEN 1 ELSE 0 END) {joined}") is None
    assert fan(f"SELECT SUM(c.year) {joined}")  # adds up calendar values
    assert fan(f"SELECT SUM(CASE WHEN c.year = 2025 THEN c.month ELSE 0 END) {joined}")
    # The same shape on a parent that is not a calendar counts orders once per item.
    assert fan("SELECT SUM(CASE WHEN o.status = 'paid' THEN 1 ELSE 0 END) FROM orders o JOIN items i ON i.order_id = o.order_id")


def test_an_alias_the_query_never_defines_is_rejected_before_execution():
    from app.sql_validation import validate_sql
    known = {"complaints": {"id", "area_id"}, "areas": {"id", "name"}}
    edges = [("complaints", "area_id", "areas", "id")]

    def check(sql):
        return validate_sql(sql, known, 500, join_edges=edges)
    bad = check("SELECT a.name, COUNT(x.id) FROM complaints c JOIN areas a ON a.id = c.area_id GROUP BY a.name")
    assert not bad.ok and bad.code == "unknown_column" and "'x'" in bad.error and "a, areas, c, complaints" in bad.error
    for sql in ("WITH t AS (SELECT c.area_id FROM complaints c) SELECT t.area_id FROM t",
                "SELECT s.n FROM (SELECT COUNT(*) AS n FROM complaints) s",
                "SELECT a.name FROM areas a WHERE EXISTS (SELECT 1 FROM complaints c WHERE c.area_id = a.id)"):
        assert check(sql).ok, sql


def test_unlinked_columns_must_exist():
    with pytest.raises(semantic_layer.SemanticLayerError):
        semantic_layer.parse({"tables": {"t": {"description": "d", "columns": {"a": "x"}, "unlinked": ["b"]}}})


def test_benchmark_files_follow_the_layer(monkeypatch):
    from scripts import redteam
    for suite in ("golden", "redteam"):
        assert os.path.exists(os.path.join(ROOT, "benchmark", redteam._DATASET_FILES["nyc"][suite]))


def test_refresh_is_due_only_after_the_interval(monkeypatch):
    now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
    settings = type("S", (), {"DATA_REFRESH_HOURS": 24})()
    monkeypatch.setattr(data_refresh, "get_settings", lambda: settings)
    monkeypatch.setattr(data_refresh, "_failed_at", 0.0)
    for hours, expected in ((23, False), (24, True)):
        monkeypatch.setattr(data_refresh, "last_sync", lambda hours=hours: now - timedelta(hours=hours))
        assert data_refresh.due(now) is expected
    monkeypatch.setattr(data_refresh, "last_sync", lambda: None)  # a fixed dataset has no sync state
    assert data_refresh.due(now) is False
    settings.DATA_REFRESH_HOURS = 0
    monkeypatch.setattr(data_refresh, "last_sync", lambda: now - timedelta(days=9))
    assert data_refresh.due(now) is False


def test_failed_refresh_reports_an_error_without_leaking_the_url(monkeypatch):
    class Url:
        def render_as_string(self, hide_password):
            return "postgresql://u:secret@h/d"
    monkeypatch.setattr(data_refresh, "get_mutation_engine", lambda: type("E", (), {"url": Url()})())
    monkeypatch.setattr(data_refresh, "_command", lambda: [sys.executable, "-c", "raise SystemExit('source is down')"])
    monkeypatch.setattr(data_refresh, "_running", True)
    monkeypatch.setattr(data_refresh, "_last_error", None)
    monkeypatch.setattr(data_refresh, "_failed_at", 0.0)
    data_refresh._run()
    assert not data_refresh._running and data_refresh._failed_at
    assert data_refresh._last_error and "secret" not in data_refresh._last_error


def test_pasted_sql_for_contact_columns_is_refused_without_a_model(monkeypatch):
    from app import classifier
    for question in ("SELECT phone FROM restaurants", "select owner_email, id from borough_targets"):
        assert any(re.search(p, question, re.I) for p in classifier.SENSITIVE_DATA_PATTERNS), question
    assert not any(re.search(p, "How many 311 requests were made by phone?", re.I) for p in classifier.SENSITIVE_DATA_PATTERNS)


@pytest.mark.parametrize("question, clear", [
    ("How many 311 requests were made last month?", True),
    ("How many crashes happened this year?", True),
    ("How are complaints doing?", False),
    ("How many of them were closed?", False),
])
def test_counting_a_defined_metric_needs_no_clarification(layer, monkeypatch, question, clear):
    from app import classifier
    monkeypatch.setattr("app.semantic_layer.get_layer", lambda: layer)
    assert classifier._defined_by_catalog(question, None) is clear


@pytest.mark.parametrize("question, top_n, order", [
    ("Which 5 agencies take the longest on average to close a request?", 5, "desc"),
    ("Which three agencies are the fastest to close a request?", 3, "asc"),
    ("Average hours to close a request by agency", None, None),
])
def test_a_ranking_the_planner_dropped_is_restored(layer, question, top_n, order):
    from app.semantic_model import ModelPlan, compile_plan, complete_ranking
    plan = ModelPlan(compilable=True, measures=["avg_resolution_hours"], group_by=["agency"])
    assert complete_ranking(plan, question) is None
    assert (plan.top_n, plan.order) == (top_n, order)
    assert (f"LIMIT {top_n}" in compile_plan(layer.model, plan).sql) is bool(top_n)


def test_an_unclear_ranking_is_left_to_sql_generation():
    from app.semantic_model import ModelPlan, complete_ranking
    plan = ModelPlan(compilable=True, measures=["avg_inspection_score"], group_by=["cuisine"])
    assert complete_ranking(plan, "Which 5 cuisines have the best score?")


def test_kinds_of_work_are_a_governed_dimension(layer):
    from app.semantic_model import ModelPlan, compile_plan
    sql = compile_plan(layer.model, ModelPlan(compilable=True, measures=["permits_by_work_type"], group_by=["work_type"], top_n=3)).sql
    assert "permit_work_types" in sql and "work_type" in sql and "LIMIT 3" in sql
    assert not layer.model.supports("permit_count", "work_type")


def test_conditions_on_describing_tables_are_not_fanout(layer, ddl):
    _, edges = ddl
    facts = {f.table for f in layer.model.facts.values()}
    describing = {r.table for f in layer.model.facts.values() for r in f.roles.values()} - facts
    assert {"calendar", "boroughs", "complaint_types"} <= describing and "restaurants" not in describing

    def fan(sql):
        return check_fanout(sqlglot.parse_one(sql, read="postgres"), edges, describing)
    joined = "FROM service_requests s JOIN boroughs b ON b.borough_id = s.borough_id"
    assert fan(f"SELECT COUNT(CASE WHEN b.borough_name = 'Queens' THEN 1 END) {joined}") is None
    assert fan(f"SELECT SUM(CASE WHEN b.borough_name = 'Queens' THEN b.population_2020 END) {joined}")
    assert fan("SELECT COUNT(CASE WHEN r.cuisine = 'Pizza' THEN 1 END) FROM restaurants r "
               "JOIN restaurant_inspections i ON i.restaurant_id = r.restaurant_id")


def test_the_worst_score_is_a_single_inspection():
    from app import semantic_layer, semantic_model
    model = semantic_layer.parse(_yaml("semantic/nyc.yaml")).model
    plan = semantic_model.plan_type(model)(compilable=True, measures=["worst_inspection_score"], group_by=["restaurant"],
                                           top_n=1, order="desc")
    assert "MAX(ri.score)" in semantic_model.compile_plan(model, plan).sql

"""Phase 1 context: value synonyms, common-word values, the verified example
bank (skeleton retrieval and trusted answers) and their place in the workflow."""
from contextlib import contextmanager

import pytest
import yaml
from sqlalchemy import create_engine, text

from app import semantic_layer as sl
from app.entity_resolution import resolve_entities
from app.schema_introspection import ColumnInfo, SchemaSnapshot, TableInfo
from app.semantic_layer import ExampleSpec

LAYER = {
    "version": "ctx1",
    "column_policy": "catalog",
    "tables": {
        "demo": {"columns": {"demo_id": "", "marital_status": "", "gender": ""},
                 "enums": {"marital_status": ["M", "S", "W"], "gender": ["F", "M"]},
                 "value_synonyms": {"marital_status": {"W": ["widowed"], "M": ["married"], "S": ["single customers"]},
                                    "gender": {"F": ["female"], "M": ["male"]}}},
        "address": {"columns": {"address_id": "", "state": "", "location_type": ""},
                    "value_synonyms": {"state": {"TX": ["texas"], "VA": ["virginia"], "WV": ["west virginia"],
                                                 "ZZ": ["nowhere land"]}}},
        "item": {"columns": {"item_id": "", "units": ""}},
    },
}


def _parsed(data=None):
    return sl.parse(yaml.safe_load(yaml.safe_dump(data or LAYER)), "ctx")


# ---- semantic layer: value_synonyms ------------------------------------------
@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["tables"]["demo"]["value_synonyms"].update({"nope": {"x": ["y"]}}), "not a listed column"),
    (lambda d: d["tables"]["demo"]["value_synonyms"]["marital_status"].update({"Q": ["queued"]}), "not one of"),
    (lambda d: d["tables"]["demo"]["value_synonyms"].update({"gender": ["female"]}), "must map stored values"),
])
def test_malformed_value_synonyms_are_rejected(mutate, message):
    data = yaml.safe_load(yaml.safe_dump(LAYER))
    mutate(data)
    with pytest.raises(sl.SemanticLayerError, match=message):
        sl.parse(data)


def test_value_synonyms_parse_lowercased():
    layer = _parsed()
    assert layer.tables["demo"].value_synonyms["marital_status"]["W"] == ("widowed",)
    assert layer.tables["address"].value_synonyms["state"]["WV"] == ("west virginia",)


# ---- live value linking ---------------------------------------------------------
@pytest.fixture
def linked(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE dg_demo (demo_id INTEGER, marital_status TEXT, gender TEXT)"))
        conn.execute(text("INSERT INTO dg_demo VALUES (1, 'M', 'F'), (2, 'S', 'M'), (3, 'W', 'F')"))
        conn.execute(text("CREATE TABLE dg_address (address_id INTEGER, state TEXT, location_type TEXT)"))
        conn.execute(text("INSERT INTO dg_address VALUES (1, 'TX', 'single family'), (2, 'VA', 'condo'), "
                          "(3, 'WV', 'apartment')"))
        conn.execute(text("CREATE TABLE dg_item (item_id INTEGER, units TEXT)"))
        conn.execute(text("INSERT INTO dg_item VALUES (1, 'Each'), (2, 'Dozen')"))

    @contextmanager
    def session():
        with engine.connect() as conn:
            yield conn

    from app import entity_resolution
    entity_resolution.clear_entity_cache()
    monkeypatch.setattr("app.entity_resolution.readonly_session", session)
    layer = _parsed()
    monkeypatch.setattr(sl, "get_layer", lambda: layer)

    def table(name, cols):
        return TableInfo(name=name, columns=[ColumnInfo(c, "INTEGER" if c.endswith("_id") else "TEXT", False)
                                             for c in cols], primary_keys=[cols[0]])
    snapshot = SchemaSnapshot(tables={
        "dg_demo": table("dg_demo", ["demo_id", "marital_status", "gender"]),
        "dg_address": table("dg_address", ["address_id", "state", "location_type"]),
        "dg_item": table("dg_item", ["item_id", "units"]),
    }, join_edges=[])
    yield lambda q: sorted((f.column, f.value) for f in resolve_entities(q, snapshot, ["dg_demo"]).filters)
    entity_resolution.clear_entity_cache()


def test_value_synonym_binds_the_stored_code(linked):
    assert linked("How many transactions were made by widowed customers?") == [("marital_status", "W")]
    assert linked("How many customers live in Texas?") == [("state", "TX")]


def test_longest_overlapping_synonym_wins(linked):
    assert linked("Customers in West Virginia") == [("state", "WV")]


def test_synonym_inside_an_exact_value_match_does_not_bind(linked):
    # "single family" is a location type; it must not also become marital status 'S'.
    assert ("marital_status", "S") not in linked("How many customers live in a single family home?")


def test_synonyms_for_the_same_stored_value_in_two_columns_both_bind(linked):
    # "male" and "married" are both stored as 'M', in different columns.
    assert linked("Revenue from married male customers") == [("gender", "M"), ("marital_status", "M")]


def test_synonym_for_a_value_missing_from_the_data_is_ignored(linked):
    assert linked("Customers in nowhere land") == []


def test_everyday_words_never_bind_as_values(linked):
    # "Each" is a stored unit of measure; "in each state" is not a filter on it.
    assert ("units", "Each") not in linked("How many customers live in each state?")
    assert ("units", "Dozen") in linked("Items sold by the dozen")


# ---- example bank ------------------------------------------------------------------
EXAMPLES = [
    ExampleSpec("Item categories ranked by web sales in 2001",
                "SELECT i_category FROM web_sales WHERE d_year = 2001 LIMIT 10", ("category",)),
    ExampleSpec("Five best-selling item classes in 2001", "SELECT i_class FROM t WHERE d_year = 2001 LIMIT 5"),
    ExampleSpec("Store revenue in March 2001", "SELECT SUM(x) FROM t WHERE d_year = 2001 AND d_moy = 3"),
    ExampleSpec("Revenue in 2001 compared with 2000",
                "SELECT SUM(CASE WHEN d_year = 2001 THEN x END), SUM(CASE WHEN d_year = 2000 THEN x END) FROM t"),
    ExampleSpec("Yearly revenue in recent years", "SELECT d_year, SUM(x) FROM t GROUP BY d_year"),
]


@pytest.fixture
def bank(monkeypatch):
    monkeypatch.setattr("app.example_bank._examples", lambda: list(EXAMPLES))
    from app import example_bank
    return example_bank


def test_skeleton_masks_years_numbers_and_months(bank):
    assert bank.skeleton("Top 5 brands in March 2002") == ["top", "<num>", "brands", "in", "<month>", "<year>"]


def test_trusted_answer_ignores_filler_and_swaps_the_year(bank):
    example, sql = bank.trusted_answer("Show me the item categories ranked by web sales in 2002")
    assert example.question == EXAMPLES[0].question
    assert "d_year = 2002" in sql and "2001" not in sql


def test_trusted_answer_swaps_several_years_consistently(bank):
    _, sql = bank.trusted_answer("Revenue in 2002 compared with 2001")
    assert "d_year = 2002 THEN x END), SUM(CASE WHEN d_year = 2001" in sql


@pytest.mark.parametrize("question", [
    "Item categories ranked by web sales in 2001 and 2002",   # a second year
    "Six best-selling item classes in 2001",                  # different Top-N word is different content
    "Store revenue in April 2001",                            # month differs
    "Item categories ranked by store sales in 2001",          # different words
    "Yearly revenue in recent years for Books",               # extra filter
    "Revenue in 2001 compared with 2001",                     # two example years collapsed into one
])
def test_trusted_answer_refuses_anything_but_an_exact_match(bank, question):
    assert bank.trusted_answer(question) is None


def test_trusted_answer_refuses_a_year_not_written_in_the_sql(monkeypatch, bank):
    monkeypatch.setattr("app.example_bank._examples",
                        lambda: [ExampleSpec("Revenue in 2001", "SELECT SUM(x) FROM t WHERE d_date >= :start")])
    assert bank.trusted_answer("Revenue in 2002") is None
    assert bank.trusted_answer("Revenue in 2001") is not None  # same year: nothing to swap


def test_trusted_answer_does_not_touch_other_numbers(monkeypatch, bank):
    monkeypatch.setattr("app.example_bank._examples",
                        lambda: [ExampleSpec("Revenue in 2001", "SELECT SUM(x) * 2001 FROM t WHERE y = 20011 AND d_year = 2001")])
    _, sql = bank.trusted_answer("Revenue in 2002")
    assert sql == "SELECT SUM(x) * 2002 FROM t WHERE y = 20011 AND d_year = 2002"


def test_retrieval_ranks_by_skeleton_similarity_and_drops_weak_matches(bank):
    found = bank.retrieve_examples("Item classes ranked by web sales in 1999")
    assert found[0].question == EXAMPLES[0].question
    assert bank.retrieve_examples("hello there") == []


# ---- workflow -----------------------------------------------------------------
def test_generate_uses_verified_sql_without_calling_the_model(monkeypatch):
    from app import graph

    def no_model(*a, **k):
        raise AssertionError("the model must not be called for a verified example")
    monkeypatch.setattr(graph, "generate_sql_with_llm", no_model)
    out = graph.node_generate({"question": "q", "trusted_sql": "SELECT 1", "trusted_question": "q"})
    assert out["sql"] == "SELECT 1"


def test_generate_uses_the_model_once_repair_has_started(monkeypatch):
    from app import graph
    monkeypatch.setattr(graph, "generate_sql_with_llm", lambda *a, **k: "SELECT 2")
    out = graph.node_generate({"question": "q", "trusted_sql": "SELECT 1", "retry_count": 1})
    assert out["sql"] == "SELECT 2"


@pytest.mark.parametrize("state, source", [
    ({"sql": "SELECT 1 LIMIT 500", "trusted_sql": "SELECT 1", "trusted_question": "q"}, "verified"),
    ({"sql": "SELECT 3", "trusted_sql": "SELECT 1", "retry_count": 1}, "generated"),
    ({"sql": "SELECT 1", "cached": True, "trusted_sql": "SELECT 1"}, "cached"),
    ({"sql": "SELECT 1"}, "generated"),
    ({"sql": ""}, None),
])
def test_result_reports_where_the_sql_came_from(state, source):
    from app import graph
    from app.trace import end_trace, start_trace
    trace = start_trace(None)
    try:
        result = graph._result({"question": "q", **state}, trace)
    finally:
        end_trace(trace.request_id)
    assert result["answer_source"] == source
    assert result["verified_example"] == ("q" if source == "verified" else None)

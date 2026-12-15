"""Phase 2: governed semantic model, deterministic SQL compiler, plan grounding."""
import os

import pytest
import sqlglot
import yaml

from app.semantic_model import (ModelError, ModelPlan, NotCompilable, compile_plan, parse_model, plan_type,
                                ungrounded)

COLUMNS = {
    "sales": ["sale_date_id", "ship_date_id", "item_id", "store_id", "customer_id", "ticket", "qty", "amount"],
    "returns": ["return_date_id", "item_id", "ticket", "qty", "amount"],
    "web": ["sale_date_id", "item_id", "customer_id", "order_no", "qty", "amount"],
    "stock": ["week_id", "item_id", "on_hand"],
    "dates": ["date_id", "year", "month", "day"],
    "items": ["item_id", "category"],
    "stores": ["store_id", "name"],
    "customers": ["customer_id", "first", "last", "address_id"],
    "addresses": ["address_id", "state"],
}
MODEL = {
    "facts": {
        "sales": {"table": "sales", "alias": "s", "roles": {
            "date": {"column": "sale_date_id", "table": "dates", "key": "date_id"},
            "item": {"column": "item_id", "table": "items", "key": "item_id"},
            "store": {"column": "store_id", "table": "stores", "key": "store_id"},
            "customer": {"column": "customer_id", "table": "customers", "key": "customer_id"}}},
        "web": {"table": "web", "alias": "w", "roles": {
            "date": {"column": "sale_date_id", "table": "dates", "key": "date_id"},
            "item": {"column": "item_id", "table": "items", "key": "item_id"},
            "customer": {"column": "customer_id", "table": "customers", "key": "customer_id"}}},
        "sales_returns": {"table": "sales", "alias": "s", "roles_from": "sales",
                          "joins": ["LEFT JOIN returns r ON r.item_id = s.item_id AND r.ticket = s.ticket"]},
        "stock": {"table": "stock", "alias": "st", "snapshot": "week_id", "roles": {
            "date": {"column": "week_id", "table": "dates", "key": "date_id"},
            "item": {"column": "item_id", "table": "items", "key": "item_id"}}},
        "people": {"table": "customers", "alias": "c", "roles": {
            "customer": {"column": "customer_id", "table": "customers", "key": "customer_id"}}},
    },
    "dimensions": {
        "year": {"role": "date", "column": "year", "type": "int"},
        "month": {"role": "date", "column": "month", "type": "int"},
        "day": {"role": "date", "column": "day", "type": "date"},
        "category": {"role": "item", "column": "category"},
        "store": {"role": "store", "column": "name", "key": "store_id"},
        "customer": {"role": "customer", "columns": ["first", "last"], "key": "customer_id"},
        "state": {"role": "customer", "column": "state",
                  "hops": [{"table": "addresses", "from": "address_id", "key": "address_id"}]},
    },
    "measures": {
        "store_revenue": {"fact": "sales", "sql": "SUM(s.amount)"},
        "store_units": {"fact": "sales", "sql": "SUM(s.qty)"},
        "web_revenue": {"fact": "web", "sql": "SUM(w.amount)"},
        "revenue": {"sum_of": ["store_revenue", "web_revenue"]},
        "tickets": {"fact": "sales", "sql": "COUNT(DISTINCT s.ticket)", "additive": False},
        "return_rate": {"fact": "sales_returns", "sql": "SUM(r.qty) * 1.0 / NULLIF(SUM(s.qty), 0)", "additive": False},
        "on_hand": {"fact": "stock", "sql": "SUM(st.on_hand)"},
        "people": {"fact": "people", "sql": "COUNT(*)"},
    },
}


def _model(mutate=None):
    data = yaml.safe_load(yaml.safe_dump(MODEL))
    if mutate:
        mutate(data)
    return parse_model(data, COLUMNS)


def plan(measures, group_by=(), filters=(), top_n=None, order=None, compilable=True):
    return ModelPlan(compilable=compilable, measures=list(measures), group_by=list(group_by), top_n=top_n,
                     order=order, filters=[{"dimension": d, "operator": op, "values": [str(v) for v in vals]}
                                           for d, op, vals in filters])


def sql_of(p, required=()):
    sql = compile_plan(_model(), p, required=required).sql
    sqlglot.parse_one(sql, read="postgres")  # always valid SQL
    return sql


# ---- parsing ------------------------------------------------------------------------
@pytest.mark.parametrize("mutate, message", [
    (lambda d: d["facts"]["sales"].update({"colour": "red"}), "unknown keys"),
    (lambda d: d["facts"]["sales"]["roles"]["date"].update({"column": "nope"}), "not a listed column"),
    (lambda d: d["dimensions"]["year"].update({"role": "warehouse"}), "no fact has the role"),
    (lambda d: d["dimensions"]["year"].update({"type": "float"}), "type must be"),
    (lambda d: d["measures"]["store_revenue"].update({"fact": "nope"}), "not declared"),
    (lambda d: d["measures"]["revenue"].update({"sum_of": ["tickets", "web_revenue"]}), "not additive"),
    (lambda d: d["measures"]["revenue"].update({"sum_of": ["on_hand", "web_revenue"]}), "snapshot"),
    (lambda d: d["measures"]["revenue"].update({"sum_of": ["revenue"]}), "single-fact"),
    (lambda d: d["facts"]["sales"].update({"alias": "s; DROP"}), "plain identifier"),
    (lambda d: d["dimensions"]["state"]["hops"][0].update({"from": "zip"}), "not a listed column"),
])
def test_malformed_model_is_rejected(mutate, message):
    with pytest.raises(ModelError, match=message):
        _model(mutate)


def test_hops_resolve_the_dimension_table():
    assert _model().dimensions["state"].table == "addresses"


# ---- compiling ----------------------------------------------------------------------
def test_single_fact_measure_uses_the_declared_role():
    sql = sql_of(plan(["store_revenue"], ["year"]))
    assert "JOIN dates date_t ON date_t.date_id = s.sale_date_id" in sql  # sold date, not ship date
    assert "GROUP BY date_t.year" in sql and "ORDER BY year" in sql


def test_all_channel_measure_is_a_union_never_a_fact_join():
    sql = sql_of(plan(["revenue"], ["category"]))
    assert sql.count("UNION ALL") == 1 and "SUM(m) AS revenue" in sql
    assert "JOIN web" not in sql and "JOIN sales" not in sql  # facts are aggregated separately


def test_keyed_entities_group_by_key_and_show_names():
    sql = sql_of(plan(["store_revenue"], ["store"], top_n=3))
    assert "GROUP BY store_t.store_id, store_t.name" in sql
    assert "store_t.store_id IS NOT NULL" in sql  # rankings leave out the NULL group
    assert "SELECT store_t.name AS store" in sql and "ORDER BY store_revenue DESC LIMIT 3" in sql
    union = sql_of(plan(["revenue"], ["customer"], top_n=5))
    assert "GROUP BY customer_id, first, last" in union and union.startswith("SELECT first, last, SUM(m)")


def test_plain_breakdowns_keep_the_null_group():
    assert "IS NOT NULL" not in sql_of(plan(["store_revenue"], ["category"]))


def test_hops_join_through_the_role_table():
    sql = sql_of(plan(["store_revenue"], ["state"]))
    assert "JOIN customers customer_t ON customer_t.customer_id = s.customer_id" in sql
    assert "JOIN addresses customer_t1 ON customer_t1.address_id = customer_t.address_id" in sql


def test_a_role_on_the_facts_own_table_is_not_a_self_join():
    sql = sql_of(plan(["people"], [], [("state", "equals", ["TX"])]))
    assert "JOIN customers" not in sql
    assert "JOIN addresses customer_t1 ON customer_t1.address_id = c.address_id" in sql


def test_return_rate_uses_the_two_key_join():
    assert "LEFT JOIN returns r ON r.item_id = s.item_id AND r.ticket = s.ticket" in sql_of(plan(["return_rate"]))


def test_compiled_tpcds_sql_passes_the_fanout_guard_and_dataset_checks(tpcds, tpcds_layer):
    """Regression: return rates tripped the fan-out guard and customer rankings the key check."""
    from app.guardrails.fanout import check_fanout
    edges = [("store_returns", "sr_item_sk", "store_sales", "ss_item_sk"),
             ("store_returns", "sr_ticket_number", "store_sales", "ss_ticket_number")]
    for measure in ("store_return_rate", "catalog_return_rate", "web_return_rate"):
        sql = compile_plan(tpcds, plan([measure], ["category"])).sql
        assert check_fanout(sqlglot.parse_one(sql, read="postgres"), edges) is None
    ranking = compile_plan(tpcds, plan(["revenue"], ["customer"], [("year", "equals", [2002])], top_n=10)).sql
    question = "Which 10 customers spent the most across all channels in 2002?"
    assert any(c.name == "rank_customers_by_key" for c in tpcds_layer.checks)
    assert [c.name for c in tpcds_layer.checks if c.violated(question, ranking)] == []


def test_snapshot_is_averaged_across_weeks_unless_one_week_is_pinned():
    averaged = sql_of(plan(["on_hand"], ["category"], [("year", "equals", [2002])]))
    assert "AVG(on_hand)" in averaged and "st.week_id AS week_id" in averaged
    pinned = sql_of(plan(["on_hand"], ["category"], [("day", "equals", ["2002-12-26"])]))
    assert "AVG" not in pinned and "date_t.day = DATE '2002-12-26'" in pinned


@pytest.mark.parametrize("filters, fragment", [
    ([("category", "equals", ["Books"])], "item_t.category = 'Books'"),
    ([("category", "in", ["Books", "Music"])], "item_t.category IN ('Books', 'Music')"),
    ([("category", "not_equals", ["Books"])], "item_t.category NOT IN ('Books')"),
    ([("year", "between", [2000, 2001])], "date_t.year BETWEEN 2000 AND 2001"),
    ([("year", "at_least", [2001])], "date_t.year >= 2001"),
    ([("category", "equals", ["Men's"])], "item_t.category = 'Men''s'"),  # quoted, never injected
])
def test_filters_are_typed_and_quoted(filters, fragment):
    assert fragment in sql_of(plan(["store_revenue"], [], filters))


@pytest.mark.parametrize("p, message", [
    (plan(["store_revenue"], compilable=False), "not expressible"),
    (plan([]), "no measure"),
    (plan(["store_revenue", "web_revenue"]), "different facts"),
    (plan(["revenue", "store_units"]), "on its own"),
    (plan(["revenue"], ["store"]), "not available"),  # web sales have no store
    (plan(["on_hand"], ["customer"]), "not available"),
    (plan(["store_revenue"], [], [("year", "equals", ["2001; DROP TABLE x"])]), "whole number"),
    (plan(["store_revenue"], [], [("day", "equals", ["yesterday"])]), "YYYY-MM-DD"),
    (plan(["store_revenue"], [], [("customer", "equals", ["Ann"])]), "cannot be filtered"),
    (plan(["store_revenue"], [], [("year", "between", [2001])]), "operator between"),
    (plan(["nope"]), "unknown ids"),
])
def test_what_cannot_be_expressed_is_refused(p, message):
    with pytest.raises(NotCompilable, match=message):
        compile_plan(_model(), p)


def test_value_linking_filters_are_added_when_the_plan_misses_them():
    sql = sql_of(plan(["store_revenue"]), required=[("addresses", "state", "TX")])
    assert "customer_t1.state = 'TX'" in sql
    already = sql_of(plan(["store_revenue"], [], [("state", "equals", ["tx"])]), required=[("addresses", "state", "TX")])
    assert already.count("state =") == 1
    with pytest.raises(NotCompilable, match="cannot be applied"):
        compile_plan(_model(), plan(["on_hand"]), required=[("addresses", "state", "TX")])


def test_plan_type_accepts_only_governed_ids():
    governed = plan_type(_model())
    assert governed.model_validate({"compilable": True, "measures": ["revenue"], "group_by": ["year"]})
    with pytest.raises(Exception):
        governed.model_validate({"measures": ["revenue_made_up"]})
    with pytest.raises(Exception):
        governed.model_validate({"filters": [{"dimension": "colour", "values": ["red"]}]})
    schema = str(governed.model_json_schema())
    assert "'enum'" in schema and "store_revenue" in schema


# ---- grounding -----------------------------------------------------------------------
@pytest.mark.parametrize("question, filters, resolved, previous, ok", [
    ("Revenue for Books", [("category", "equals", ["Books"])], [], None, True),
    ("Revenue on Sundays", [("category", "equals", ["Sunday"])], [], None, True),            # plural
    ("Revenue for Bookshelves", [("category", "equals", ["Books"])], [], None, False),       # not a prefix match
    ("Revenue for widowed customers", [("category", "equals", ["W"])], ["W"], None, True),     # value linking
    ("Revenue by month", [("category", "equals", ["Books"])], [], None, False),               # invented
    ("Only the top 3", [("category", "equals", ["Books"])], [], {"filters": [
        {"dimension": "category", "values": ["Books"]}]}, True),                                # carried over
    ("Revenue in 2001", [("year", "equals", [2001])], [], None, True),
    ("Revenue last year", [("year", "equals", [2002])], [], None, True),                    # relative
    ("Revenue by category", [("year", "equals", [2002])], [], None, False),                   # invented year
    ("Revenue in December 2002", [("month", "equals", [12])], [], None, True),
    ("Stock on 2002-12-26", [("day", "equals", ["2002-12-26"])], [], None, True),
    ("Current stock", [("day", "equals", ["2002-12-26"])], [], None, True),
    ("Stock by category", [("day", "equals", ["2002-12-26"])], [], None, False),
])
def test_plan_values_must_be_backed_by_the_conversation(question, filters, resolved, previous, ok):
    reason = ungrounded(_model(), plan(["store_revenue"], [], filters), question, resolved, previous)
    assert (reason is None) == ok, reason


# ---- the shipped TPC-DS model ---------------------------------------------------------
@pytest.fixture(scope="module")
def tpcds_layer():
    from app.semantic_layer import parse
    path = os.path.join(os.path.dirname(__file__), "..", "semantic", "tpcds.yaml")
    with open(path) as f:
        return parse(yaml.safe_load(f))


@pytest.fixture(scope="module")
def tpcds(tpcds_layer):
    return tpcds_layer.model


def test_every_measure_compiles_with_every_dimension_it_supports(tpcds):
    compiled = 0
    for m in tpcds.measures:
        sqlglot.parse_one(compile_plan(tpcds, plan([m])).sql, read="postgres")
        for d in tpcds.dimensions:
            if not tpcds.supports(m, d):
                with pytest.raises(NotCompilable):
                    compile_plan(tpcds, plan([m], [d]))
                continue
            for p in (plan([m], [d]), plan([m], [d], top_n=5)):
                sqlglot.parse_one(compile_plan(tpcds, p).sql, read="postgres")
                compiled += 1
    assert compiled > 400


def test_tpcds_catalog_sales_use_billing_roles_and_the_sold_date(tpcds):
    sql = compile_plan(tpcds, plan(["catalog_sales_revenue"], ["year", "billing_state"])).sql
    assert "date_t.d_date_sk = cs.cs_sold_date_sk" in sql and "cs.cs_bill_addr_sk" in sql
    assert "cs_ship_date_sk" not in sql


def test_tpcds_marital_code_and_state_are_filters_on_the_right_columns(tpcds):
    sql = compile_plan(tpcds, plan(["store_transactions"], [], [("marital_status", "equals", ["W"])])).sql
    assert "demographics_t.cd_marital_status = 'W'" in sql and "COUNT(DISTINCT ss.ss_ticket_number)" in sql


# ---- workflow ------------------------------------------------------------------------
def test_previous_plan_comes_from_the_last_compiled_answer():
    from app.graph import _previous_model_plan
    history = [
        {"role": "user", "content": "Revenue by category", "metadata": None},
        {"role": "assistant", "content": "...", "metadata": {"governed_plan": {"measures": ["revenue"]}}},
        {"role": "user", "content": "And by year?", "metadata": None},
        {"role": "assistant", "content": "...", "metadata": {"governed_plan": None}},
    ]
    assert _previous_model_plan(history) == {"question": "Revenue by category", "plan": {"measures": ["revenue"]}}
    assert _previous_model_plan([]) is None


def test_generate_uses_compiled_sql_without_calling_the_model(monkeypatch):
    from app import graph

    def no_model(*a, **k):
        raise AssertionError("compiled SQL needs no generation call")
    monkeypatch.setattr(graph, "generate_sql_with_llm", no_model)
    # No cross-check candidate either (with a model configured, SQL_CANDIDATES=2 asks for one).
    monkeypatch.setattr(graph, "has_llm_runtime", lambda: False)
    assert graph.node_generate({"question": "q", "compiled_sql": "SELECT 1"})["sql"] == "SELECT 1"


@pytest.mark.parametrize("state, source, has_plan", [
    ({"sql": "SELECT 1", "compiled_sql": "SELECT 1", "governed_plan": {"m": 1}}, "compiled", True),
    ({"sql": "SELECT 2", "compiled_sql": "SELECT 1", "governed_plan": {"m": 1}, "retry_count": 1}, "generated", False),
    ({"sql": "SELECT 1", "cached": True, "governed_plan": {"m": 1}}, "cached", True),
])
def test_result_marks_compiled_sql_and_keeps_its_plan(state, source, has_plan):
    from app import graph
    from app.trace import end_trace, start_trace
    trace = start_trace(None)
    try:
        result = graph._result({"question": "q", **state}, trace)
    finally:
        end_trace(trace.request_id)
    assert result["answer_source"] == source
    assert (result["governed_plan"] is not None) == has_plan


def _compile(tpcds_layer, model_plan, question, linked=(), previous=None):
    from app import graph
    from app.entity_resolution import EntityResolution
    from app.query_spec import FilterSpec, QuerySpec
    resolution = EntityResolution(filters=[FilterSpec(f"{t}.{c}", "equals", v, table=t, column=c, source="value")
                                           for t, c, v in linked])
    spec = QuerySpec()
    return graph._compile_governed(tpcds_layer, model_plan, question, resolution, previous, spec, None), spec


def test_governed_plan_compiles_and_its_text_filters_become_provable(tpcds_layer):
    out, spec = _compile(tpcds_layer, plan(["store_transactions"], [], [("marital_status", "equals", ["W"])]),
                         "How many store transactions came from widowed customers?",
                         linked=[("customer_demographics", "cd_marital_status", "W")])
    assert "cd_marital_status = 'W'" in out["compiled_sql"]
    assert out["governed_plan"]["measures"] == ["store_transactions"]
    # The spec now names the filter, so validation proves it is in the SQL.
    assert [(f.column, f.value) for f in spec.filters] == [("cd_marital_status", "W")]


def test_value_linking_filter_the_planner_dropped_is_added(tpcds_layer):
    out, _ = _compile(tpcds_layer, plan(["store_sales_revenue"]), "Store sales revenue for Books",
                      linked=[("item", "i_category", "Books")])
    assert "i_category = 'Books'" in out["compiled_sql"]


@pytest.mark.parametrize("model_plan, question", [
    (plan(["store_sales_revenue"], [], [("category", "equals", ["Books"])]), "Store sales revenue by year"),
    (plan(["store_sales_revenue"], compilable=False), "Store sales growth from 2001 to 2002"),
    (plan(["revenue"], ["store"]), "Revenue by store"),  # web sales have no store: not approximated
])
def test_unbacked_or_inexpressible_plans_fall_back_to_generation(tpcds_layer, model_plan, question):
    out, _ = _compile(tpcds_layer, model_plan, question)
    assert out == {}


def test_planner_asks_for_the_governed_plan_with_room_for_it(monkeypatch, tpcds):
    """Regression: a planning error is swallowed (returns None), so the governed call path needs its own test."""
    from app import llm, query_planning
    seen = {}

    def fake(prompt, schema, system=None, purpose="", max_tokens=None):
        seen.update(prompt=prompt, schema=schema, system=system, max_tokens=max_tokens)
        return schema.model_validate({"model": {"compilable": True, "measures": ["revenue"], "group_by": ["year"]}})
    monkeypatch.setattr(llm, "has_llm_runtime", lambda: True)
    monkeypatch.setattr(llm, "generate_structured", fake)
    out = query_planning.plan_question("Revenue by year", "schema", model=tpcds, model_context="MEASURES ...",
                                       previous={"question": "Revenue", "plan": {"measures": ["revenue"]}})
    assert out is not None and out.model.measures == ["revenue"]
    assert seen["max_tokens"] >= 1024 and "governed MEASURES" in seen["system"]
    assert "PREVIOUS QUESTION AND PLAN" in seen["prompt"] and "MEASURES ..." in seen["prompt"]
    plain = query_planning.plan_question("Revenue by year", "schema")
    assert plain is not None and getattr(plain, "model", None) is None  # no governed plan without a model


def test_values_listed_as_separate_filters_mean_any_of_them(tpcds):
    """GJ02: "each type of location (condo, apartment, single family)" came back as three
    equals filters ANDed together, which matched nothing."""
    p = plan(["customer_count"], ["customer_location_type"],
             [("customer_location_type", "equals", [v]) for v in ("apartment", "single family", "condo")])
    sql = compile_plan(tpcds, p).sql
    assert "ca_location_type IN ('apartment', 'single family', 'condo')" in sql
    assert sql.count("ca_location_type =") == 0
    # Other operators on the same dimension are kept as they are.
    p = plan(["customer_count"], [], [("customer_location_type", "equals", ["condo"]),
                                     ("customer_location_type", "not_equals", ["apartment"])])
    sql = compile_plan(tpcds, p).sql
    assert "= 'condo'" in sql and "NOT IN ('apartment')" in sql


def test_shipping_address_is_its_own_role(tpcds):
    """GR07: "by shipping address" grouped by the billing address, the only address the model had."""
    for measure, column in (("web_sales_revenue", "ws.ws_ship_addr_sk"), ("catalog_sales_revenue", "cs.cs_ship_addr_sk")):
        sql = compile_plan(tpcds, plan([measure], ["shipping_county"], top_n=5)).sql
        assert column in sql and "_bill_addr_sk" not in sql
    with pytest.raises(NotCompilable):  # store sales have no shipping address
        compile_plan(tpcds, plan(["store_sales_revenue"], ["shipping_state"]))

"""The answering loop: what the model may decide, and what code insists on whatever it decides."""
import pytest
import sqlglot

from app import agent, value_index
from app.agent import Step, Tried
from app.guardrails.errors import GuardrailError


def step(action, **kw):
    kw.setdefault("parts", [{"asked": "the count", "how": "COUNT(*)"}])
    return Step.model_validate({"thinking": "", "note": f"{action} step", "action": action, **kw})


def rows(*values, name="n", label=None):
    if label:
        return {"columns": [label, name], "rows": [{label: a, name: b} for a, b in values], "truncated": False}
    return {"columns": [name], "rows": [{name: v} for v in values], "truncated": False}


class Loop:
    """Runs the loop on scripted model steps and scripted query results; keeps the prompts."""

    def __init__(self, steps, results=None, **kw):
        self.prompts, self.ran, steps = [], [], iter(steps)

        def ask(system, user):
            self.prompts.append(user)
            item = next(steps)
            if isinstance(item, Exception):
                raise item
            return item

        def run(sql, number):
            self.ran.append(sql)
            out = (results or {}).get(sql)
            if isinstance(out, tuple):
                return Tried(number, sql, code=out[0], error=out[1])
            return Tried(number, sql, result=out or rows(5))
        self.out = agent.investigate(kw.pop("question", "how many?"), "SCHEMA", run,
                                     lambda word: f"found {word}", ask=ask, **kw)


# ---- deciding ------------------------------------------------------------------------------------
def test_looks_up_then_queries_then_answers():
    loop = Loop([step("look_up", look_up=["mould", "mold"]), step("query", queries=["Q"]),
                 step("answer", answer_query=1, answer="There were 5.", assumptions=["counted reports"])])
    out = loop.out
    assert (out.kind, out.query.sql, out.answer, out.assumptions) == ("answer", "Q", "There were 5.", ["counted reports"])
    assert "found mould\nfound mold" in loop.prompts[1] and "QUERY 1" in loop.prompts[2]
    assert [s["kind"] for s in out.steps] == ["look_up", "query"]


def test_a_draft_that_covers_the_question_needs_one_model_call():
    loop = Loop([step("answer", answer_query=1, answer="5 in all.")], draft_sql="DRAFT")
    assert loop.out.query.source == "compiled" and loop.ran == ["DRAFT"] and len(loop.prompts) == 1


def test_a_draft_that_misses_part_of_the_question_is_replaced():
    loop = Loop([step("query", queries=["PER PERSON"]), step("answer", answer_query=2, answer="The Bronx.")],
                {"DRAFT": rows(("Brooklyn", 9), label="b"), "PER PERSON": rows(("Bronx", 2), label="b")}, draft_sql="DRAFT")
    assert loop.out.query.sql == "PER PERSON" and not loop.out.confirmed


def test_an_independent_query_with_the_same_rows_confirms_the_draft():
    loop = Loop([step("query", queries=["OWN"]), step("answer", answer_query=2, answer="5")], draft_sql="DRAFT")
    assert loop.out.confirmed


def test_can_ask_the_person_and_can_say_the_data_has_nothing():
    asked = Loop([step("ask_user", question="Which period?", options=["2025", "2026"])]).out
    assert (asked.kind, asked.question, asked.options) == ("ask", "Which period?", ["2025", "2026"])
    none = Loop([step("not_in_data", question="No subway data.")]).out
    assert (none.kind, none.detail) == ("not_in_data", "No subway data.")


# ---- what code insists on --------------------------------------------------------------------------
def test_an_uncovered_part_sends_the_step_back_once():
    unfinished = step("answer", answer_query=1, answer="Brooklyn", parts=[{"asked": "per person", "how": ""}])
    loop = Loop([step("query", queries=["Q"]), unfinished, unfinished])
    assert "you left uncovered: per person" in loop.prompts[2] and loop.out.kind == "answer" and len(loop.prompts) == 3


def test_no_answer_without_a_query_that_ran():
    loop = Loop([step("answer", answer="About a million."), step("query", queries=["BAD"]),
                 *[step("answer", answer="Still a million.")] * 4], {"BAD": ("unknown_column", "no column x")})
    assert "no result to answer from" in loop.prompts[1] and "no column x" in loop.prompts[2]
    assert loop.out.kind != "answer"


@pytest.mark.parametrize("text, kept", [
    ("Noise fell from 200 to 150, down 25%.", True), ("50 fewer than before.", True),
    ("Noise fell from 200 to 150, about 7,300 a day.", False)])
def test_numbers_in_the_text_must_come_from_the_results(text, kept):
    answer = step("answer", answer_query=1, answer=text)
    loop = Loop([step("query", queries=["Q"]), answer, answer, answer], {"Q": rows(200, 150)})
    assert loop.out.answer == (text if kept else "") and loop.out.kind == "answer"


def test_a_sum_done_in_the_models_head_is_sent_back_to_be_done_in_sql():
    days = rows(*[(d, 10 + i) for i, d in enumerate("ABCDEFG")], label="day")
    loop = Loop([step("query", queries=["BY DAY"]), step("answer", answer_query=1, answer="Weekdays: 60."),
                 step("query", queries=["BY KIND"]), step("answer", answer_query=2, answer="Weekdays: 60.")],
                {"BY DAY": days, "BY KIND": rows(("weekday", 60), ("weekend", 31), label="kind")})
    assert "60 in your answer is in no result" in loop.prompts[2]
    assert loop.out.query.sql == "BY KIND" and loop.out.answer == "Weekdays: 60."


def test_a_refusal_on_sensitive_data_ends_the_loop():
    loop = Loop([step("query", queries=["PHONES", "NARROWER"]), step("answer", answer_query=2, answer="5")],
                {"PHONES": ("sensitive_column", "restricted")})
    assert (loop.out.kind, loop.out.code, loop.ran) == ("failed", "sensitive_column", ["PHONES"])


def test_an_outage_after_a_good_query_still_answers_and_says_it_is_unchecked():
    from app.answer_checks import confidence
    loop = Loop([step("query", queries=["Q"]), GuardrailError("llm_timeout")])
    assert loop.out.kind == "answer" and loop.out.cut_short and loop.out.query.sql == "Q"
    assert confidence("generated", None, False, [], False, {"cut_short": True})["level"] == "low"
    with pytest.raises(GuardrailError):  # nothing found yet: "try again", not "unsupported"
        Loop([GuardrailError("llm_timeout")])


def test_steps_are_limited_and_repeats_are_not_run_again():
    loop = Loop([step("query", queries=["Q"])] * 6)
    assert loop.ran == ["Q"] and len(loop.prompts) == 6 and loop.out.cut_short
    assert "This is the last step" in loop.prompts[-1] and "QUERY 1 again" in loop.prompts[2]


def test_a_column_total_is_a_supported_number():
    by_kind = Tried(1, "Q", result=rows(*[(k, 10 + i) for i, k in enumerate("ABCDEFG")], label="kind"))
    assert agent.unsupported("91 in all.", "", [by_kind]) == [] and agent.unsupported("60 of them.", "", [by_kind]) == [60]


def test_only_the_sentence_with_an_unsupported_number_is_left_out():
    change = Tried(1, "Q", result={"columns": ["kind", "june", "july"], "truncated": False, "rows": [
        {"kind": "Residential", "june": 34039, "july": 29971}, {"kind": "Street", "june": 23790, "july": 25405},
        {"kind": "Vehicle", "june": 6024, "july": 5088}]})

    def part(text):
        return agent.supported_part(text, "", [change])
    good = "Residential noise fell by 4,068. Street noise rose by 1,615."
    assert part(good) == good
    assert part(good + " That is 7,777 a day.") == good
    assert part("It is 7,777 a day. Street noise rose by 1,615.") == ""


def test_an_output_name_inside_order_by_is_written_out_for_postgres():
    from app.graph import _order_by_names
    known = {"t": {"kind", "a", "b"}}

    def fixed(sql):
        return _order_by_names(sqlglot.parse_one(sql, read="postgres"), known, "postgres")
    assert fixed("SELECT kind, SUM(a) - SUM(b) AS change FROM t GROUP BY kind ORDER BY ABS(change) DESC").endswith(
        "ORDER BY ABS((SUM(a) - SUM(b))) DESC")
    assert fixed("SELECT kind, SUM(a) AS total FROM t GROUP BY kind ORDER BY total DESC") is None
    assert fixed("SELECT kind AS a FROM t ORDER BY ABS(a)") is None  # a real column keeps its meaning


# ---- the values in the data ------------------------------------------------------------------------
INDEX = {("problems", "category"): {"MOLD": 85, "PESTS": 160},
         ("codes", "text"): {"Evidence of rats or live rats": 1, "Food preparation area": 1, "Temperature not kept": 1},
         ("vehicles", "kind"): {"Sport Utility Vehicle": 89000, "Sedan": 87000, "SUV": 2}}


class Snapshot:
    tables = {name: type("T", (), {"row_count": n})() for name, n in
              (("problems", 9000), ("codes", 3), ("vehicles", 200000))}


@pytest.fixture
def indexed(monkeypatch):
    monkeypatch.setattr(value_index, "load", lambda snapshot: INDEX)


def test_a_word_is_found_as_a_word_and_not_inside_others(indexed):
    found = value_index.search("rat", INDEX)
    assert [(f["column"], f["total"]) for f in found] == [("text", 1)]
    assert "'MOLD' (85 rows)" in value_index.describe("mould", Snapshot)  # another spelling
    assert "Sport Utility Vehicle" in value_index.describe("SUV", Snapshot)  # rare: show what is usual
    assert "no category column" in value_index.describe("xyzzy", Snapshot)


def test_filters_are_checked_against_the_values_that_exist(indexed):
    def notes(sql):
        return value_index.filter_notes(sqlglot.parse_one(sql, read="postgres"), Snapshot)
    broad, found = notes("SELECT 1 FROM codes c WHERE c.text ILIKE '%rat%' OR c.text ILIKE '%rat%'")
    assert broad.startswith(value_index.STRAY) and "'Temperature'" in broad and "matches 3 values" in found
    assert "no value 'Mold'" in notes("SELECT 1 FROM problems WHERE category = 'Mold'")[0]
    assert notes("SELECT 1 FROM problems WHERE category IN ('MOLD', 'PESTS')") == []


# ---- through the whole workflow --------------------------------------------------------------------
@pytest.fixture
def workflow(monkeypatch, tmp_path):
    """ask(question, *steps): the real graph on a demo database; the model's replies are scripted."""
    from app import classifier, db, graph, llm
    from app.config import get_settings
    from scripts.seed_db import run as seed
    url = f"sqlite:///{tmp_path}/agent.db"
    settings = get_settings()
    for name, value in (("DATABASE_URL", url), ("APP_DATABASE_URL", ""), ("AGENT_LOOP", "on"), ("SQL_CACHE_SIZE", 0)):
        monkeypatch.setattr(settings, name, value)
    db.reset_engine()
    seed(scale=0.1, db_url=url)
    graph.reset_schema_cache()
    for module in (graph, llm):
        monkeypatch.setattr(module, "has_llm_runtime", lambda: True)
    prompts = []

    def ask(question, *steps, label="in_scope", history=None):
        replies = iter(steps)

        def model(prompt, schema, system=None, purpose="", **kw):
            prompts.append((purpose, prompt))
            if schema is Step:
                return next(replies)
            return classifier.IntentAndPlanPayload(label=label, reason="r")
        monkeypatch.setattr(llm, "generate_structured", model)
        return graph.run_question(question, history or [])
    ask.prompts = prompts
    yield ask
    db.reset_engine()
    graph.reset_schema_cache()


COUNT = "SELECT COUNT(*) AS n FROM dg_orders LIMIT 1"


def test_workflow_answers_with_the_models_words_and_shows_its_steps(workflow):
    out = workflow("How many buys were made?", step("query", queries=[COUNT]),
                   step("answer", answer_query=1, answer="Quite a few."), label="ambiguous")
    assert out["classification"] == "in_scope" and out["answer"] == "Quite a few." and out["rows"][0]["n"] > 0
    assert [s["kind"] for s in out["investigation"]] == ["query"] and out["answer_source"] == "generated"
    assert "checked against each part" in " ".join(out["confidence"]["reasons"])
    assert "dg_products" in workflow.prompts[-1][1]  # the whole schema, not the tables a keyword search picked


def test_a_repeated_question_keeps_its_answer_while_the_rows_are_the_same(workflow, monkeypatch):
    import sqlalchemy as sa
    from app import cache
    from app.config import get_settings
    from app.db import get_engine
    monkeypatch.setattr(get_settings(), "SQL_CACHE_SIZE", 10)
    monkeypatch.setattr(get_settings(), "RESULT_CACHE_SIZE", 0)
    steps = [step("query", queries=[COUNT]), step("answer", answer_query=1, answer="Quite a few.")]
    try:
        workflow("How many buys were made?", *steps)
        again = workflow("How many buys were made?")
        assert again["cached"] and again["answer"] == "Quite a few."
        with get_engine().begin() as conn:
            conn.execute(sa.text("DELETE FROM dg_orders WHERE order_id = (SELECT MIN(order_id) FROM dg_orders)"))
        changed = workflow("How many buys were made?")
        assert changed["cached"] and changed["answer"] != "Quite a few."
    finally:
        cache.sql_cache.clear()


def test_workflow_keeps_every_guardrail(workflow):
    written = "UPDATE dg_orders SET status = 'x'"
    out = workflow("How many buys were made?", step("query", queries=[written, "SELECT email FROM dg_customers"]))
    assert out["error_code"] == "sensitive_column" and not out["rows"] and not out["sql"]
    calls = len(workflow.prompts)
    out = workflow("Delete all orders from 2024")
    assert out["classification"] == "unsupported" and "agent_step" not in [p for p, _ in workflow.prompts[calls:]]


def test_workflow_asks_back_and_declines(workflow):
    out = workflow("Show me the performance", step("ask_user", question="Sales or deliveries?"), label="ambiguous")
    assert out["classification"] == "ambiguous" and "Sales or deliveries?" in out["answer"] and not out["sql"]
    out = workflow("How warm is the warehouse?", step("not_in_data", question="No sensor data."), label="not_in_schema")
    assert out["classification"] == "not_in_schema" and "No sensor data." in out["answer"]


def test_rows_of_created_tables_are_never_sent_to_the_loop(monkeypatch):
    from app import graph, user_tables
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "AGENT_LOOP", "on")
    monkeypatch.setattr(graph, "has_llm_runtime", lambda: True)
    monkeypatch.setitem(user_tables._info, "friends", object())
    assert graph._use_agent("How many crashes were there?", [])
    assert not graph._use_agent("How many friends are in friends?", [])
    after = [{"role": "assistant", "content": "", "metadata": {"selected_tables": ["friends"]}}]
    assert not graph._use_agent("and the oldest one?", after)


# ---- figures said about the wrong thing, and rows the model cannot see ---------------------------
def test_a_figure_put_with_the_wrong_name_is_sent_back_then_left_out():
    result = {"Q": rows(("Bronx", 11898), ("Brooklyn", 18029), label="borough_name")}
    wrong = step("answer", answer_query=1, answer="Two boroughs stand out. Brooklyn had 11,898.")
    right = step("answer", answer_query=1, answer="Brooklyn had 18,029.")
    loop = Loop([step("query", queries=["Q"]), wrong, right], result)
    assert loop.out.answer == "Brooklyn had 18,029."
    assert "11,898 is the figure for Bronx, but you wrote it about Brooklyn" in loop.prompts[2]
    assert Loop([step("query", queries=["Q"]), wrong, wrong, wrong], result).out.answer.startswith(
        "Two boroughs stand out. Bronx has the lowest n of the 2 shown, 11,898; Brooklyn has the highest, 18,029.")


def test_the_model_is_told_which_rows_it_cannot_see():
    many = Tried(1, "Q", result=rows(*range(agent.SHOWN_ROWS + 5)))
    assert "5 more rows that you cannot see" in agent.render_result(many)
    assert "cannot see" not in agent.render_result(Tried(1, "Q", result=rows(1, 2)))
    assert "Note: groups overlap" in agent.render_result(Tried(1, "Q", result=rows(1), advice="groups overlap"))


def test_a_query_whose_join_repeats_rows_does_not_run(workflow):
    repeated = ("SELECT b.status, COUNT(*) AS n FROM dg_orders o JOIN (SELECT DISTINCT status, customer_id FROM dg_orders) b "
                "ON b.customer_id = o.customer_id GROUP BY b.status LIMIT 10")
    out = workflow("How many buys were made?", step("query", queries=[repeated]), step("query", queries=[COUNT]),
                   step("answer", answer_query=2, answer="Quite a few."), label="ambiguous")
    assert "counts rows more than once" in workflow.prompts[-2][1] and out["sql"].startswith("SELECT COUNT(*)")


def test_an_answer_that_stops_before_its_list_is_sent_back():
    result = {"Q": rows(("Bronx", 11898), ("Brooklyn", 18029), label="borough_name")}
    cut = step("answer", answer_query=1, answer="The boroughs with the most are:")
    full = step("answer", answer_query=1, answer="The boroughs with the most are: Brooklyn 18,029, Bronx 11,898.")
    loop = Loop([step("query", queries=["Q"]), cut, full], result)
    assert loop.out.answer.endswith("11,898.") and "stops at a colon" in loop.prompts[2]
    assert Loop([step("query", queries=["Q"]), cut, cut, cut], result).out.answer == ""  # the table speaks for itself


def test_two_lists_are_compared_in_sql_not_by_eye():
    a, b = rows(("11201", 9), ("11233", 8), ("11226", 7), ("10001", 6), label="zip"), rows(
        ("11226", 5), ("10451", 4), ("11233", 3), label="zip")
    both = rows(("11233", 8), ("11226", 7), label="zip")
    by_eye = step("answer", answer_query=1, answer="In both lists: 11233 and 11226.")
    loop = Loop([step("query", queries=["A", "B"]), by_eye, step("query", queries=["BOTH"]),
                 step("answer", answer_query=3, answer="In both lists: 11233 and 11226.")], {"A": a, "B": b, "BOTH": both})
    assert "you compared QUERY 1 and QUERY 2 yourself" in loop.prompts[2] and loop.out.query.sql == "BOTH"
    # naming the top of a list, or places that every result has, is an ordinary answer
    top = step("answer", answer_query=1, answer="11201 leads, then 11233.")
    assert len(Loop([step("query", queries=["A", "B"]), top], {"A": a, "B": b}).prompts) == 2
    same = rows(("11201", 1), ("11233", 2), ("11226", 3), ("10001", 4), label="zip")
    assert len(Loop([step("query", queries=["A", "S"]), by_eye], {"A": a, "S": same}).prompts) == 2


def test_a_pattern_that_hits_other_words_is_sent_back_once():
    from app.value_index import _stray
    values = ["Evidence of rats", "Internal temperature", "Operated without a permit"]
    assert _stray("%rat%", values) == values[1:]
    assert _stray("%cycle%", ["Motorcycle", "Bicycle"]) == [] and _stray("%heat%", ["Heating", "No heat"]) == []
    assert _stray("rat%", values) == [] and _stray("%a b%", values) == []

    noted = Tried(1, "BROAD", result=rows(20908), notes=["Too broad: LIKE '%rat%' also matches 'temperature'"])
    steps = iter([step("query", queries=["BROAD"]), step("answer", answer_query=1, answer="20,908."),
                  step("query", queries=["EXACT"]), step("answer", answer_query=2, answer="1,363.")])
    prompts = []
    out = agent.investigate("rats?", "SCHEMA", lambda sql, n: noted if sql == "BROAD" else Tried(n, sql, result=rows(1363)),
                            str, ask=lambda s, u: prompts.append(u) or next(steps))
    assert out.answer == "1,363." and "counts things nobody asked for" in prompts[2]

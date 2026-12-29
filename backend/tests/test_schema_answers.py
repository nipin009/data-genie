"""Questions about the tables themselves: read in general, continued by short replies, answered from the live schema."""
import pytest

from app import schema_answers
from app.schema_introspection import ColumnInfo, SchemaSnapshot, TableInfo


def _snap():
    def table(name, rows, *columns):
        return TableInfo(name, [ColumnInfo(c, "INTEGER", True, is_pk=i == 0) for i, c in enumerate(columns)],
                         [columns[0]], [], rows)
    tables = [table("dg_orders", 5000, "order_id", "customer_id", "order_date", "total_amount"),
              table("dg_customers", 300, "customer_id", "customer_name", "region_id"),
              table("dg_regions", 5, "region_id", "region_name")]
    return SchemaSnapshot({t.name: t for t in tables}, [("dg_orders", "customer_id", "dg_customers", "customer_id"),
                                                        ("dg_customers", "region_id", "dg_regions", "region_id")])


def _chat(*questions):
    """Answers to consecutive questions, each seeing the ones before it."""
    history, answers = [], []
    for q in questions:
        out = schema_answers.answer(q, history, _snap(), use_model=False)
        answers.append(out["answer"])
        history += [{"role": "user", "content": q},
                    {"role": "assistant", "content": "", "metadata": {"classification": "schema_request",
                                                                      "schema_plan": out["plan"]}}]
    return answers, history


@pytest.mark.parametrize("question", ["number of columns in each", "number of coulmns in each table",
                                      "how many fields does every table have"])
def test_columns_are_counted_for_every_table(question):
    text = _chat(question)[0][0]
    assert "9 columns" in text
    assert "| `dg_orders` | 4 |" in text and "| `dg_regions` | 2 |" in text


def test_short_replies_continue_the_structure_question():
    replies = ["all", "for this:\nregions", "what about orders?", "and its types?"]
    answers, history = _chat("number of columns in each", *replies)
    for i, reply in enumerate(replies, 1):
        assert schema_answers.continues(reply, schema_answers.previous_turn(history[:i * 2], _snap()), _snap()), reply
    assert "| `dg_customers` | 3 |" in answers[1]
    assert "`dg_regions` has **2 columns**" in answers[2] and "follow-up" in answers[2]
    assert "`dg_orders` has **4 columns**" in answers[3]
    assert "`dg_orders`" in answers[4] and "whole number" in answers[4]


@pytest.mark.parametrize("question", ["how many orders this year", "orders in Europe", "top 5 customers", "thanks",
                                      "show all customers", "tell me a joke"])
def test_data_questions_do_not_continue_a_structure_question(question):
    previous = schema_answers.previous_turn(_chat("list all tables")[1], _snap())
    assert not schema_answers.continues(question, previous, _snap())
    assert not schema_answers.asks_about_structure(question, _snap())


def test_a_short_reply_after_a_data_answer_is_not_a_structure_question():
    history = [{"role": "user", "content": "orders by region"},
               {"role": "assistant", "content": "", "metadata": {"classification": "in_scope",
                                                                 "selected_tables": ["dg_orders"]}}]
    previous = schema_answers.previous_turn(history, _snap())
    assert not schema_answers.continues("all", previous, _snap())
    out = schema_answers.answer("what columns does that table have", history, _snap(), use_model=False)
    assert "`dg_orders` has **4 columns**" in out["answer"]


@pytest.mark.parametrize("question, expected", [
    ("which table has the most columns", "`dg_orders` has the most columns: **4 columns**"),
    ("top 2 biggest tables", "2. `dg_customers`"),
    ("which tables have more than 2 columns", "2 of the 3 tables"),
    ("which tables have a region_id column", "2 tables match"),
    ("how are orders and regions connected", "through `dg_customers`"),
    ("columns in custmers", "I took \"custmers\" as `dg_customers`"),
    ("what is the regions table about", "**`dg_regions`**"),
])
def test_structure_questions_are_read_in_general(question, expected):
    assert expected in _chat(question)[0][0]


def test_exact_row_counts_of_a_named_table_are_left_to_a_query():
    assert schema_answers.asks_about_structure("rows in each table", _snap())
    assert not schema_answers.asks_about_structure("how many rows in the orders table", _snap())


def test_names_and_figures_from_the_model_are_checked(monkeypatch):
    from app import llm
    monkeypatch.setattr(llm, "generate_structured", lambda *a, **k: schema_answers.SchemaPlan(
        asks=["find"], explanation="There are 99 of them.",
        matches=[{"table": "orders", "columns": ["total_amount", "made_up"], "why": "holds order values"},
                 {"table": "invented", "why": "x"}, {"table": "regions", "why": "might be related"}]))
    text = schema_answers.answer("where is money stored", [], _snap())["answer"]
    assert "`dg_orders`" in text and "`total_amount`" in text and "holds order values" in text
    assert "invented" not in text and "dg_regions" not in text and "made_up" not in text and "99" not in text


def test_a_model_failure_still_gives_an_answer(monkeypatch):
    from app import llm

    def fail(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(llm, "generate_structured", fail)
    assert schema_answers.answer("where is customer region stored", [], _snap())["answer"]


def test_the_highest_row_is_named_not_the_first():
    from app.answer import grounded_answer
    rows = [{"borough": "Manhattan", "target": 12000}, {"borough": "Brooklyn", "target": 20000},
            {"borough": "Staten Island", "target": 2500}]
    text = grounded_answer("targets", ["borough", "target"], rows)
    assert text.startswith("Brooklyn has the highest target of the 3 shown, 20,000; Staten Island has the lowest, 2,500")
    rows.sort(key=lambda r: r["target"])
    assert grounded_answer("targets", ["borough", "target"], rows).startswith("Staten Island has the lowest")


def test_a_follow_up_works_through_the_chat_api():
    from fastapi.testclient import TestClient

    from app.main import app
    client = TestClient(app)
    first = client.post("/api/chat", json={"message": "number of coulmns in each"}).json()
    reply = client.post("/api/chat", json={"message": "all", "conversation_id": first["conversation_id"]}).json()
    assert first["classification"] == reply["classification"] == "schema_request"
    assert "| `dg_orders` |" in reply["answer"]


def test_asking_to_see_the_rows_of_a_table_is_a_data_question():
    from app.classifier import _deterministic_intent_guard
    assert _deterministic_intent_guard("show all rows of the customers table") is None
    assert _deterministic_intent_guard("show the columns of the customers table").label == "schema_request"


def test_a_model_mislabel_on_table_rows_is_corrected(monkeypatch):
    from app import classifier
    from app.guardrails.scope import build_vocabulary
    monkeypatch.setattr(classifier, "_classify_with_llm",
                        lambda *a, **k: classifier.Classification("schema_request", ""))
    vocab = build_vocabulary(["dg_customers"], {"dg_customers": ["customer_id"]}, [], prefix="dg_")
    for question in ("show all rows of the customers table", "how many rows in the customers table"):
        assert classifier.classify(question, [], [], vocab=vocab).label == "in_scope", question


def test_where_something_is_stored_needs_no_model_to_route():
    from app.classifier import _deterministic_intent_guard
    assert _deterministic_intent_guard("where is money related data stored").label == "schema_request"

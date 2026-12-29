"""Changing your own tables from the chat: proposed, approved by the person, then applied, and nothing else."""
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import llm, table_changes
from app import user_tables as ut
from app.table_changes import ChangePlan
from tests.test_user_tables import db, make  # noqa: F401  (fixture)


@pytest.fixture
def chat(db, monkeypatch):  # noqa: F811
    """say(text, plan) sends a message; ``plan`` is what the model would return (None: it must not be called)."""
    from app.config import get_settings
    from app.main import app
    monkeypatch.setattr(get_settings(), "SEMANTIC_STRICT", False)  # this database holds only created tables
    client, state = TestClient(app), {"cid": None}

    def say(text, plan=None):
        def model(*a, **k):
            assert plan is not None, "the model must not be called"
            return ChangePlan.model_validate(plan)
        monkeypatch.setattr(llm, "generate_structured", model)
        body = client.post("/api/chat", json={"message": text, "conversation_id": state["cid"]}).json()
        state["cid"] = body["conversation_id"]
        return body
    say.client = client
    say.decide = lambda body, decision="approve": client.post(
        f"/api/table-changes/{body['assistant_message_id']}", json={"decision": decision})
    say.state = state
    return say


def ready(*steps, note=""):
    return {"status": "ready", "steps": list(steps), "note": note}


CREATE = {"op": "create_table", "table": "Team Budget", "columns": [{"name": "Department"}, {"name": "amount", "type": "integer"}],
          "rows": [["Sales", "5000"], ["HR", "1200"]]}


def rows(name="budgets"):
    return ut.read_rows(name)["rows"]


def test_what_was_already_said_is_kept_and_never_lost(chat, monkeypatch):
    """The draft and the model's own question go back to it with the next message."""
    draft = {"op": "create_table", "table": "items"}
    asked = "I'll call it items. Shall I use name, quantity and price as columns?"
    body = chat("Can you create a table for me? Name items?", {
        "known": ["the table is called items"], "missing": ["columns"], "status": "need_info",
        "question": asked, "steps": [draft]})
    assert body["classification"] == "table_change" and body["table_change"]["status"] == "need_info"
    assert asked in body["answer"] and ut.all_tables() == []
    prompts = []
    monkeypatch.setattr(llm, "generate_structured", lambda prompt, *a, **k: prompts.append(prompt) or
                        ChangePlan.model_validate(ready({**draft, "columns": [{"name": "name"}]})))
    body = chat.client.post("/api/chat", json={"message": "yes", "conversation_id": chat.state["cid"]}).json()
    assert body["table_change"]["status"] == "pending"
    assert "the table is called items" in prompts[0] and asked in prompts[0]


def test_every_request_is_read_by_the_model(chat, monkeypatch):
    make(rows=[{"borough": "Bronx"}])
    chat("hello")
    for question in ("want to create a new table, can we do that", "drop the table budgets", "truncate budgets"):
        chat.state["cid"] = None
        body = chat(question, {"status": "need_info", "question": "The model's own words."})
        assert "The model's own words." in body["answer"], question


def test_a_discussed_change_can_be_dropped(chat):
    chat("create a table", {"status": "need_info", "question": "What for?"})
    assert chat("forget about it", {"status": "cancel"})["table_change"]["status"] == "rejected"


def test_requests_the_wording_check_misses_are_routed_by_the_classifier(db, monkeypatch):  # noqa: F811
    from app import classifier, graph
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "SEMANTIC_STRICT", False)
    make()
    monkeypatch.setattr(classifier, "_classify_with_llm", lambda *a, **k: classifier.Classification("table_change", ""))
    monkeypatch.setattr(llm, "generate_structured", lambda *a, **k: ChangePlan.model_validate(ready(CREATE)))
    out = graph.node_classify({"question": "I need somewhere to keep track of my budgets"})
    assert out["table_change"]["status"] == "pending"


def test_nothing_is_saved_until_approved(chat):
    body = chat("create a table team budget with department and amount", ready(CREATE))
    assert "Nothing has changed yet" in body["answer"] and "| Sales | 5000 |" in body["answer"]
    assert body["table_change"]["button"] == "Create table" and body["sql"] is None
    assert ut.all_tables() == []
    done = chat.decide(body).json()
    assert done["status"] == "applied" and "2 rows" in done["result"]
    assert [r["department"] for r in rows("team_budget")] == ["Sales", "HR"]
    assert [r["id"] for r in rows("team_budget")] == [1, 2]
    assert chat.decide(body).status_code == 409  # a second click does nothing
    assert len(rows("team_budget")) == 2
    history = chat.client.get(f"/api/history/{chat.state['cid']}").json()["messages"]
    assert history[-1]["metadata"]["table_change"]["status"] == "applied"


def test_typed_yes_and_no_decide_without_the_model(chat):
    make(rows=[{"borough": "Bronx", "amount": 1}])
    add = ready({"op": "add_rows", "table": "budgets", "row_columns": ["borough", "amount"], "rows": [["Queens", "7"]]})
    first = chat("add Queens 7 to budgets", add)
    body = chat("no")
    assert body["table_change"]["status"] == "rejected" and len(rows()) == 1
    assert body["table_change"]["resolves"]["message_id"] == first["assistant_message_id"]
    assert chat.decide(first).status_code == 409
    chat("add Queens 7 to budgets", add)
    assert chat("Yes, go ahead!")["table_change"]["status"] == "applied"
    assert [r["borough"] for r in rows()] == ["Bronx", "Queens"]


def test_yes_without_a_proposal_changes_nothing(chat, monkeypatch):
    make(rows=[{"borough": "Bronx"}])
    monkeypatch.setattr(table_changes, "decide", lambda *a: pytest.fail("nothing to approve"))
    chat("hello")
    chat("yes")
    assert len(rows()) == 1


def test_rows_can_be_changed_and_deleted_with_a_preview(chat):
    make(rows=[{"borough": "Bronx", "amount": 100}, {"borough": "Queens", "amount": 200}])
    body = chat("increase budgets amount by 10% for bronx", ready(
        {"op": "update_rows", "table": "budgets", "where": [{"column": "borough", "value": "bronx"}],
         "changes": [{"column": "amount", "how": "multiply", "value": "1.1"}]}))
    assert "Change 1 row" in body["answer"] and "100 → **110**" in body["answer"]
    assert [r["amount"] for r in rows()] == [100, 200]
    chat.decide(body)
    assert [r["amount"] for r in rows()] == [110, 200]
    body = chat("delete the Queens row from budgets", ready(
        {"op": "delete_rows", "table": "budgets", "where": [{"column": "borough", "value": "Queens"}]}))
    assert body["table_change"]["danger"] and "cannot be undone" in body["answer"] and len(rows()) == 2
    assert chat("ok")["table_change"]["status"] == "pending" and len(rows()) == 2  # too casual for a deletion


def test_columns_can_be_added_renamed_retyped_and_deleted_together(chat):
    make(columns=(("borough", "text"), ("amount", "text")), rows=[{"borough": "Bronx", "amount": "1,200"}])
    body = chat("tidy the budgets columns: change amount to a number, rename it to total, add a notes column", ready(
        {"op": "change_column_type", "table": "budgets", "column": "amount", "type": "integer"},
        {"op": "rename_column", "table": "budgets", "column": "amount", "new_name": "total"},
        {"op": "add_column", "table": "budgets", "column": "Notes"}))
    assert body["table_change"]["button"] == "Approve all 3 steps"
    assert ut.get("budgets").columns == (("borough", "text"), ("amount", "text"))
    chat.decide(body)
    assert ut.get("budgets").columns == (("borough", "text"), ("total", "integer"), ("notes", "text"))
    assert rows()[0]["total"] == 1200
    chat.decide(chat("delete the notes column from budgets", ready(
        {"op": "delete_column", "table": "budgets", "column": "notes"})))
    assert "notes" not in rows()[0]


def test_empty_and_delete_a_table(chat):
    make(rows=[{"borough": "Bronx"}, {"borough": "Queens"}])
    body = chat("truncate budgets", ready({"op": "empty_table", "table": "budgets"}))
    assert "all 2 rows" in body["answer"] and len(rows()) == 2
    assert chat("yes")["table_change"]["status"] == "applied"
    assert rows() == []
    body = chat("now drop the table", ready({"op": "delete_table", "table": "budgets"}))
    assert [t.name for t in ut.all_tables()] == ["budgets"]
    chat.decide(body)
    assert ut.all_tables() == []


def test_steps_are_saved_together_or_not_at_all(db, monkeypatch):  # noqa: F811
    make(rows=[{"borough": "Bronx"}])
    with pytest.raises(ut.TableError):
        with ut.transaction():
            ut.add_rows("budgets", [{"borough": "Queens"}], "me", "analyst")
            ut.alter("budgets", "add_column", "me", "analyst", column="note", kind="text")
            ut.alter("budgets", "drop_column", "me", "analyst", column="missing")
    assert len(rows()) == 1 and "note" not in rows()[0]


def test_a_table_changed_since_the_proposal_is_left_alone(chat):
    make(rows=[{"borough": "Bronx"}])
    body = chat("empty budgets", ready({"op": "empty_table", "table": "budgets"}))
    ut.add_rows("budgets", [{"borough": "Queens"}], "me", "analyst")
    done = chat.decide(body).json()
    assert done["status"] == "failed" and "changed after I showed you" in done["result"]
    assert len(rows()) == 2


def test_adjusting_a_proposal_replaces_it(chat):
    first = chat("create a table team budget with department and amount", ready(CREATE))
    second = chat("call it costs instead", ready({**CREATE, "table": "costs"}))
    assert second["table_change"]["resolves"] == {"message_id": first["assistant_message_id"], "status": "replaced"}
    assert chat.decide(first).status_code == 409
    chat.decide(second)
    assert [t.name for t in ut.all_tables()] == ["costs"]


@pytest.mark.parametrize("step, says", [
    ({"op": "delete_rows", "table": "budgets", "where": [{"column": "borough", "value": "Atlantis"}]}, "Bronx"),
    ({"op": "delete_rows", "table": "budgets"}, "Which rows"),
    ({"op": "add_rows", "table": "budgets", "row_columns": ["amount"], "rows": [["lots"]]}, "expected a number"),
    ({"op": "add_column", "table": "nowhere", "column": "x"}, "no table named"),
    ({"op": "delete_table", "table": "ut_secret"}, "no table named"),
    ({"op": "delete_table", "table": "datagenie_messages"}, "no table named"),
])
def test_what_cannot_be_done_is_explained_and_changes_nothing(chat, db, step, says):  # noqa: F811
    make(rows=[{"borough": "Bronx", "amount": 1}])
    body = chat("change the budgets table", ready(step))
    assert body["table_change"]["status"] == "need_info" and says in body["answer"]
    assert len(rows()) == 1
    with db.connect() as conn:
        assert conn.execute(sa.text("SELECT note FROM ut_secret")).scalar() == "keep"


def test_dataset_tables_are_refused_even_if_the_model_agrees(monkeypatch, db):  # noqa: F811
    from app.semantic_layer import get_layer
    from tests.test_schema_answers import _snap
    make()
    snap = _snap()
    ut.merge_into(snap, get_layer())
    out = table_changes.respond("delete all orders", [], snap, "me", "local")
    assert out["classification"] == "unsupported" and "read-only" in out["answer"]
    monkeypatch.setattr(llm, "generate_structured", lambda *a, **k: ChangePlan.model_validate(
        ready({"op": "delete_table", "table": "dg_orders"})))
    out = table_changes.respond("tidy up and change budgets", [], snap, "me", "local")
    assert out["classification"] == "unsupported" and "dg_orders" in out["answer"]


def test_only_the_owner_can_approve_or_change(chat, db):  # noqa: F811
    make(rows=[{"borough": "Bronx"}], owner="someone_else")
    plan = ChangePlan.model_validate(ready({"op": "empty_table", "table": "budgets"}))
    out = table_changes.propose(plan, type("S", (), {"tables": {}})(), "me", "analyst")
    assert "Only the person who created" in out["answer"]
    body = chat("empty budgets", ready({"op": "empty_table", "table": "budgets"}))  # local role: may edit
    with pytest.raises(PermissionError):
        table_changes.decide(body["assistant_message_id"], "approve", "intruder", "analyst")
    assert len(rows()) == 1


def test_questions_are_not_mistaken_for_changes(db):  # noqa: F811
    from tests.test_schema_answers import _snap
    make()
    for question in ("list all tables", "total amount in budgets", "how did orders change last year",
                     "what columns does budgets have", "top 5 customers", "orders by region"):
        assert not table_changes.is_request(question, _snap(), None), question


def test_earlier_changes_do_not_colour_the_next_question():
    from app.guardrails.input_guard import sanitize_history
    history = [{"role": "user", "content": "orders by region"},
               {"role": "assistant", "content": "", "metadata": {"sql": "SELECT 1"}},
               {"role": "user", "content": "delete the HR row"},
               {"role": "assistant", "content": "", "metadata": {"table_change": {"status": "applied"}}}]
    assert sanitize_history(history) == ["user: orders by region", "assistant SQL: SELECT 1"]
    assert "user: delete the HR row" in sanitize_history(history, table_changes=True)


@pytest.mark.parametrize("label", ["not_in_schema", "unsupported"])
def test_the_model_cannot_overlook_a_created_table(db, monkeypatch, label):  # noqa: F811
    from app import classifier, graph
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "SEMANTIC_STRICT", False)
    make()
    monkeypatch.setattr(classifier, "_classify_with_llm", lambda *a, **k: classifier.Classification(label, "no such column"))
    assert graph.node_classify({"question": "what is the total amount in budgets?"})["classification"] == "in_scope"
    assert graph.node_classify({"question": "what is the average salary in budgets?"})["classification"] == label
    assert graph.node_classify({"question": "predict the amount in budgets"})["classification"] == "unsupported"


def test_the_model_decides_when_table_words_are_not_fully_understood(chat, monkeypatch):
    make()
    friends = {"op": "create_table", "table": "friends", "columns": [{"name": "name"}, {"name": "phone"}]}
    body = chat("make me a table called friends, name phone", ready(friends))
    assert body["table_change"]["status"] == "pending"
    chat.state["cid"] = None
    calls = []
    monkeypatch.setattr(table_changes, "_plan", lambda *a: calls.append(1) or ChangePlan(status="not_a_change"))
    def ask(q):
        return chat.client.post("/api/chat", json={"message": q}).json()["classification"]
    assert ask("which table has the wibble name") == "schema_request" and calls == [1]
    assert ask("list all tables") == "schema_request" and calls == [1]  # fully understood: no extra call
    def down(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(table_changes, "_plan", down)
    assert ask("which table has the wibble name") == "schema_request"


def test_the_model_is_told_which_tables_already_exist(chat, monkeypatch):
    from tests.test_schema_answers import _snap
    make()
    prompts = []
    monkeypatch.setattr(llm, "generate_structured",
                        lambda prompt, *a, **k: prompts.append(prompt) or ChangePlan(status="not_a_change"))
    table_changes.respond("tell me the name of the table with refunds", [], _snap(), "local", "local", maybe=True)
    assert "- budgets (" in prompts[0] and "dg_orders" in prompts[0].split("CITY DATA")[-1]


@pytest.mark.parametrize("question, refused", [
    ("By how many percent did crashes change from 2025 to 2026?", False),
    ("Change in crashes by month", False),
    ("I'd like to see how much the crashes increase in winter", False),
    ("Delete all crashes from 2025", True),
    ("Please update the crashes table and set persons_killed to 0", True),
])
def test_a_question_about_how_data_changed_is_not_a_request_to_change_it(monkeypatch, question, refused):
    """City data is read-only either way; what matters is that the question gets an answer."""
    snap = type("Snap", (), {"tables": {"crashes": None}})()
    monkeypatch.setattr(ut, "enabled", lambda: True)
    monkeypatch.setattr(table_changes, "_plan", lambda *a: pytest.fail("no model call is needed to tell"))
    out = table_changes.respond(question, [], snap, "local", "local")
    assert (out is not None) is refused
    if refused:
        assert "read-only" in out["answer"]


# ---- a plan that does not fit what is in the database ----
FILL = {"op": "add_rows", "table": "budgets", "row_columns": ["borough", "amount"], "rows": [["Bronx", "1"], ["Queens", "2"]]}
AGAIN = {"op": "create_table", "table": "budgets", "columns": [{"name": "borough"}]}


@pytest.fixture
def plans(chat, monkeypatch):
    """ask(text, plan, plan, ...): the model returns the plans in turn; ask.prompts is what it was sent."""
    def ask(text, *answers):
        queue, ask.prompts = list(answers), []

        def model(prompt, *a, **k):
            ask.prompts.append(prompt)
            return ChangePlan.model_validate(queue.pop(0))
        monkeypatch.setattr(llm, "generate_structured", model)
        body = chat.client.post("/api/chat", json={"message": text, "conversation_id": chat.state["cid"]}).json()
        chat.state["cid"] = body["conversation_id"]
        assert not queue, "the model was asked less often than expected"
        return body
    return ask


def test_a_plan_that_does_not_fit_is_thought_over_not_shown_as_an_error(plans):
    make(rows=[{"borough": "Bronx", "amount": 1}])
    body = plans("fill the budgets table", ready(AGAIN, FILL), ready(FILL, note="budgets already exists, so I use it."))
    assert body["table_change"]["status"] == "pending" and "another name" not in body["answer"]
    assert "budgets already exists" in body["answer"] and "1 row now and will have 3" in body["answer"]
    assert "problem" not in body["table_change"] and len(rows()) == 1
    assert "already exists" in plans.prompts[1] and "1 row now" in plans.prompts[0]
    assert plans("yues fill it")["table_change"]["status"] == "applied" and len(rows()) == 3


def test_the_model_knows_what_was_already_done(plans):
    plans("create a table", ready({**CREATE, "table": "budgets"}))
    plans("yes")
    plans("fill it", {"status": "need_info", "question": "With what?"})
    assert "DONE IN THIS CHAT:\n- Created `budgets`" in plans.prompts[0] and "<applied>" in plans.prompts[0]


def test_thinking_again_stops_and_explains(plans):
    make()
    body = plans("create budgets", ready(AGAIN), ready(AGAIN))  # the same plan again
    assert body["table_change"]["status"] == "need_info" and "already exists" in body["answer"]


@pytest.mark.parametrize("first, second", [
    (AGAIN, [{"op": "delete_table", "table": "budgets"}, AGAIN]),
    ({"op": "delete_rows", "table": "budgets"}, [{"op": "delete_rows", "table": "budgets", "every_row": True}]),
])
def test_a_second_plan_cannot_get_past_a_check_by_destroying_more(plans, first, second):
    make(rows=[{"borough": "Bronx"}])
    body = plans("change the budgets table", ready(first), ready(*second))
    assert body["table_change"]["status"] == "need_info" and len(rows()) == 1


def test_values_in_the_table_are_shown_to_the_person_but_never_sent_to_the_model(plans):
    make(rows=[{"borough": "Zanzibar"}])
    gone = {"op": "delete_rows", "table": "budgets", "where": [{"column": "borough", "value": "Atlantis"}]}
    ask = {"status": "need_info", "question": "I found no Atlantis. Which one?"}
    body = plans("delete Atlantis from the budgets table", ready(gone), ask)
    assert "I found no Atlantis" in body["answer"] and "Zanzibar" in body["answer"]
    sent = plans.prompts[:]
    plans("hmm", ask)
    kind = {"op": "change_column_type", "table": "budgets", "column": "borough", "type": "integer"}
    assert "Zanzibar" in plans("make borough a number", ready(kind), ready(kind))["answer"]
    assert "Zanzibar" not in "".join(sent + plans.prompts)


@pytest.mark.parametrize("text, op, says", [
    ("yues", "add_rows", "yes"), ("yes fill it", "add_rows", "yes"), ("Yes, in this same table please", "add_rows", "yes"),
    ("yes add them to budgets", "add_rows", "yes"), ("sure go ahead", "add_rows", "soft"), ("ok", "add_rows", "soft"),
    ("yes but only 10 rows", "add_rows", ""), ("yes delete it", "add_rows", ""), ("yes delete all", "delete_rows", ""),
    ("yes?", "add_rows", ""), ("not yes", "add_rows", ""), ("no", "add_rows", ""), ("this table", "add_rows", ""),
])
def test_agreeing_in_everyday_words(text, op, says):
    assert table_changes.agreement(text, {"steps": [{"op": op, "table": "budgets"}]}) == says


@pytest.mark.parametrize("step", [
    {"op": "change_column_type", "table": "budgets", "column": "amount", "type": "decimal"},
    {"op": "describe_table", "table": "budgets", "description": "Yearly budgets"},
    {"op": "describe_table", "table": "budgets"},
])
def test_a_step_that_changes_nothing_is_not_proposed(plans, step):
    make()
    ask = {"status": "already_there", "question": "budgets already has amount. Shall I fill it?"}
    body = plans("add a column amount to budgets", ready(step), ask)
    assert body["table_change"]["status"] == "need_info" and "Shall I fill it?" in body["answer"]
    assert "nothing to change" in plans.prompts[1]


def test_an_empty_reply_goes_back_to_the_model_instead_of_a_stock_sentence(plans):
    make()
    ask = {"status": "need_info", "question": "budgets already has amount. Shall I fill it?"}
    body = plans("add a column amount to budgets", {"status": "need_info"}, ask)
    assert "Shall I fill it?" in body["answer"] and "neither steps nor a question" in plans.prompts[1]
    assert "It is there." in plans("add amount", {"status": "need_info", "note": "It is there."})["answer"]
    body = plans("fill it", ready({"op": "add_rows", "table": "budgets"}), ask)
    assert "No values were given" in plans.prompts[1] and body["table_change"]["status"] == "need_info"

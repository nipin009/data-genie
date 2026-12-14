"""Phase 5: confirmed answers -> verified examples, thumbs-down -> golden cases."""
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app import semantic_layer, verified_bank
from app.verified_bank import Rejected

DEFAULT = Path(__file__).resolve().parents[1] / "semantic" / "default.yaml"


@pytest.fixture
def bank(monkeypatch, tmp_path):
    """The example bank of the (pinned) demo layer, in a temporary file; no golden file."""
    path = tmp_path / "default.examples.yaml"
    monkeypatch.setattr(semantic_layer, "examples_path", lambda layer_path=None: path)
    monkeypatch.setattr(verified_bank, "golden_file", lambda: None)
    semantic_layer.reset_layer()
    yield path
    semantic_layer.reset_layer()


def _golden(tmp_path, *questions):
    path = tmp_path / "golden.yaml"
    cases = [{"id": f"G{i}", "category": "simple", "question": q, "reference_sql": "SELECT 1"}
             for i, q in enumerate(questions, 1)]
    path.write_text("# header comment\nquestions:\n" + yaml.safe_dump(cases, sort_keys=False))
    return path


# ---- the bank is part of the layer -----------------------------------------------------------
def test_bank_examples_are_merged_into_the_layer(tmp_path):
    layer_file = tmp_path / "shop.yaml"
    layer_file.write_text(DEFAULT.read_text())
    base = semantic_layer.load(layer_file)
    assert semantic_layer.examples_path(layer_file) == tmp_path / "shop.examples.yaml"
    (tmp_path / "shop.examples.yaml").write_text(yaml.safe_dump({"examples": [
        {"question": "Orders per sales region last quarter", "sql": "SELECT 1"}]}))
    merged = semantic_layer.load(layer_file)
    assert len(merged.examples) == len(base.examples) + 1 and merged.digest != base.digest
    (tmp_path / "shop.examples.yaml").write_text("examples: {not: a list}")
    with pytest.raises(semantic_layer.SemanticLayerError, match="must be a list"):
        semantic_layer.load(layer_file)


def test_an_added_example_answers_its_question_at_once(bank):
    from app.example_bank import trusted_answer
    question = "How many orders shipped by courier each weekday"
    assert trusted_answer(question) is None
    entry = verified_bank.add_example(question, "SELECT COUNT(*) FROM dg_orders;", ["orders"], added_by="ana",
                                      run=False)
    assert entry["sql"] == "SELECT COUNT(*) FROM dg_orders" and entry["added_by"] == "ana"
    assert bank.read_text().startswith("# Verified examples")
    found = trusted_answer(question)  # the layer reloaded the bank
    assert found is not None and found[1] == "SELECT COUNT(*) FROM dg_orders"
    with pytest.raises(Rejected, match="Already answered"):
        verified_bank.add_example(question, "SELECT 2", run=False)


@pytest.mark.parametrize("question, sql, message", [
    ("Orders", "SELECT 1", "needs a question"),
    ("Delete the old orders please", "DELETE FROM dg_orders", "SELECT"),
])
def test_examples_must_be_real_selects(bank, question, sql, message):
    with pytest.raises(Rejected, match=message):
        verified_bank.check_example(question, sql, run=False)


def test_examples_never_answer_or_resemble_golden_questions(bank, monkeypatch, tmp_path):
    golden = _golden(tmp_path, "Total revenue by product category in 2024")
    monkeypatch.setattr(verified_bank, "golden_file", lambda: golden)
    with pytest.raises(Rejected, match="golden case G1"):
        verified_bank.check_example("Total revenue by product category in 2023", "SELECT 2023", run=False)
    verified_bank.check_example("Average delivery days per courier", "SELECT 1", run=False)


def test_examples_must_run_and_return_rows(bank, monkeypatch):
    def empty(sql, require_rows=True):
        raise Rejected("The SQL returns no data, so it cannot serve as a verified answer.")
    monkeypatch.setattr(verified_bank, "_check_sql", empty)
    with pytest.raises(Rejected, match="no data"):
        verified_bank.add_example("Average delivery days per courier", "SELECT 1")
    assert not bank.exists()


# ---- golden cases from reviewed feedback ---------------------------------------------------
def test_reviewed_case_is_appended_to_the_golden_file(bank, tmp_path):
    golden = _golden(tmp_path, "How many orders were placed?")
    case = {"id": "FB-1234abcd", "category": "ranking", "question": "Top 3 couriers by late deliveries",
            "reference_sql": "SELECT courier FROM t\n ORDER BY late DESC LIMIT 3;", "ordered": True,
            "user_comment": "wrong courier", "needs_review": False}
    stored = verified_bank.add_golden_case(case, golden, run=False)
    assert "user_comment" not in stored and stored["reference_sql"].endswith("LIMIT 3")
    text = golden.read_text()
    assert text.startswith("# header comment")  # comments survive: the case is appended
    assert [c["id"] for c in yaml.safe_load(text)["questions"]] == ["G1", "FB-1234abcd"]


@pytest.mark.parametrize("case, message", [
    ({"id": "X", "category": "feedback", "question": "q one", "reference_sql": "SELECT 1"}, "category"),
    ({"id": "G1", "category": "simple", "question": "Something new", "reference_sql": "SELECT 1"}, "already has a case"),
    ({"id": "X", "category": "simple", "question": "how many  orders were placed?", "reference_sql": "SELECT 1"},
     "already has this question"),
    ({"id": "X", "category": "simple", "question": "Revenue by courier"}, "reference_sql"),
])
def test_bad_golden_cases_are_refused(bank, tmp_path, case, message):
    golden = _golden(tmp_path, "How many orders were placed?")
    with pytest.raises(Rejected, match=message):
        verified_bank.add_golden_case(case, golden, run=False)


def test_a_declined_case_needs_no_reference(bank, tmp_path):
    golden = _golden(tmp_path, "How many orders were placed?")
    case = {"id": "FB-1", "category": "permission_denied", "question": "Drop the orders table",
            "expect_class": "unsupported"}
    assert verified_bank.add_golden_case(case, golden, run=False)["expect_class"] == "unsupported"


def test_golden_cases_must_not_be_answered_by_examples(bank, tmp_path):
    verified_bank.add_example("Average delivery days per courier", "SELECT 1", run=False)
    golden = _golden(tmp_path, "How many orders were placed?")
    with pytest.raises(Rejected, match="verified example"):
        verified_bank.add_golden_case({"id": "X", "category": "simple", "question": "Average delivery days per courier",
                                       "reference_sql": "SELECT 1"}, golden, run=False)


# ---- export and promotion -------------------------------------------------------------------
def test_export_ids_are_stable_and_reviewer_edits_survive(monkeypatch):
    from scripts import export_feedback_cases as export
    rated = [
        {"message_id": "abcdef1234", "question": "Revenue by courier", "comment": "wrong", "classification": "in_scope",
         "sql": "SELECT 1", "row_count": 3, "answer_source": "generated", "assumptions": ["x"],
         "alternative_sql": "SELECT 2"},
        {"message_id": "zzzz9999", "question": "How many orders were placed?", "sql": "SELECT 3"},
        {"message_id": "yyyy8888", "question": "revenue  by courier", "sql": "SELECT 4"},
    ]
    monkeypatch.setattr(export, "feedback_cases", lambda rating, limit: rated)
    cases = export.build_candidates("down", golden_questions=["How many orders were placed?"])
    assert [c["id"] for c in cases] == ["FB-abcdef12"]  # golden question and duplicate skipped
    assert cases[0]["suggested_reference_sql"] == "SELECT 2" and cases[0]["needs_review"] is True
    reviewed = [{**cases[0], "reference_sql": "SELECT 9", "needs_review": False}]
    assert export.merge(reviewed, cases) == reviewed
    examples = export.build_candidates("up")
    assert examples[0]["id"] == "EX-abcdef12" and examples[0]["approve"] is False


def test_promotion_marks_entries_and_keeps_rejections_for_another_look():
    from scripts.promote_reviewed import _ready_case, promote
    entries = [
        {"id": "A", "needs_review": False, "reference_sql": "SELECT 1"},
        {"id": "B", "needs_review": False, "reference_sql": "SELECT 2"},
        {"id": "C", "needs_review": True},
        {"id": "D", "needs_review": False, "reference_sql": "SELECT 3", "promoted": "2026-01-01"},
    ]

    def add(entry):
        if entry["id"] == "B":
            raise Rejected("bad reference")
    counts = promote(entries, _ready_case, add)
    assert counts == {"promoted": 1, "rejected": 1, "waiting": 1}
    assert entries[0]["promoted"] and entries[1]["rejected"] == "bad reference" and "promoted" not in entries[1]


# ---- admin API -------------------------------------------------------------------------------
def _request():
    return SimpleNamespace(state=SimpleNamespace(principal="admin@example", role="admin"))


def test_admin_confirms_an_answer_as_a_verified_example(monkeypatch):
    from app import main
    seen = {}
    monkeypatch.setattr(main.store, "answered_message", lambda mid: {
        "message_id": mid, "question": "Revenue by courier", "sql": "SELECT 1", "classification": "in_scope"})
    monkeypatch.setattr(verified_bank, "add_example", lambda q, sql, tags, added_by, source: seen.update(
        q=q, sql=sql, added_by=added_by, source=source) or {"question": q})
    out = main.add_verified_example(main.VerifiedExampleRequest(message_id="m1"), _request())
    assert out["status"] == "added" and seen == {"q": "Revenue by courier", "sql": "SELECT 1",
                                                 "added_by": "admin@example", "source": "message:m1"}


@pytest.mark.parametrize("message, status", [
    (None, 404),
    ({"question": "Tell me a joke", "sql": None, "classification": "unrelated"}, 400),
])
def test_only_answers_with_sql_can_be_confirmed(monkeypatch, message, status):
    from fastapi import HTTPException
    from app import main
    monkeypatch.setattr(main.store, "answered_message", lambda mid: message)
    with pytest.raises(HTTPException) as err:
        main.add_verified_example(main.VerifiedExampleRequest(message_id="m1"), _request())
    assert err.value.status_code == status


def test_a_rejected_example_is_reported(monkeypatch):
    from fastapi import HTTPException
    from app import main
    monkeypatch.setattr(main.store, "answered_message", lambda mid: {"question": "Revenue by courier", "sql": "SELECT 1",
                                                                     "classification": "in_scope"})

    def reject(*a, **k):
        raise Rejected("Too close to golden case G1")
    monkeypatch.setattr(verified_bank, "add_example", reject)
    with pytest.raises(HTTPException) as err:
        main.add_verified_example(main.VerifiedExampleRequest(message_id="m1"), _request())
    assert err.value.status_code == 422 and "G1" in err.value.detail

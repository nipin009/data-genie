"""Tables people create on the Data page: editing them, keeping everything else safe, asking about them.

Runs on SQLite offline. Set USER_TABLES_TEST_URL to a scratch Postgres database to run the same
tests there too (schema, TRUNCATE and ALTER differ).
"""
import os

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import user_tables as ut
from app.schema_introspection import ColumnInfo, SchemaSnapshot, TableInfo
from app.semantic_layer import get_layer
from app.sql_validation import validate_sql

URLS = ["sqlite"] + ([os.environ["USER_TABLES_TEST_URL"]] if os.getenv("USER_TABLES_TEST_URL") else [])
ME = ("me", "analyst")


@pytest.fixture(params=URLS, ids=lambda u: u.split(":")[0].split("+")[0])
def db(request, monkeypatch, tmp_path):
    from app import db as dbmod
    from app import graph
    from app.config import get_settings
    url = f"sqlite:///{tmp_path}/t.db" if request.param == "sqlite" else request.param
    settings = get_settings()
    for name, value in (("DATABASE_URL", url), ("APP_DATABASE_URL", f"sqlite:///{tmp_path}/app.db"),
                        ("MUTATION_DATABASE_URL", ""), ("USER_TABLES_ENABLED", True),
                        ("USER_TABLES_SCHEMA", "ut_test")):
        monkeypatch.setattr(settings, name, value)
    dbmod.reset_engine()
    graph.reset_schema_cache()
    engine = dbmod.get_engine()

    def clean():
        with engine.begin() as conn:
            if engine.dialect.name == "postgresql":
                conn.execute(sa.text("DROP SCHEMA IF EXISTS ut_test CASCADE"))
                conn.execute(sa.text("DROP TABLE IF EXISTS ut_secret"))
    clean()
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE ut_secret (id int, note text)"))
        conn.execute(sa.text("INSERT INTO ut_secret VALUES (1, 'keep')"))
    yield engine
    clean()
    ut._info.clear()
    dbmod.reset_engine()
    graph.reset_schema_cache()


def make(name="budgets", columns=(("borough", "text"), ("amount", "decimal"), ("due", "date"), ("paid", "boolean")),
         rows=None, owner="me"):
    return ut.create(name, columns, owner, "Yearly budgets", rows)


# ---- the whole life of a table ---------------------------------------------------------
def test_create_fill_edit_empty_and_delete(db):
    make(rows=[{"borough": "Bronx", "amount": "1,250.50", "due": "2026-12-31", "paid": "yes"}])
    assert ut.add_rows("budgets", [{"borough": "Queens"}, {"borough": "O'Brien; DROP TABLE x"}], *ME) == 2
    page = ut.read_rows("budgets")
    assert page["total"] == 3
    assert page["rows"][0] == {"id": 1, "borough": "Bronx", "amount": 1250.5, "due": "2026-12-31", "paid": True}
    assert page["rows"][2]["borough"] == "O'Brien; DROP TABLE x"
    assert ut.update_row("budgets", 2, {"amount": 7, "paid": False}, *ME)["amount"] == 7
    assert ut.update_row("budgets", 1, {"amount": ""}, *ME)["amount"] is None
    assert ut.delete_rows("budgets", [3], *ME) == 1
    assert ut.truncate("budgets", "budgets", *ME) == 2
    assert ut.read_rows("budgets") == {"rows": [], "total": 0}
    assert [t.name for t in ut.all_tables()] == ["budgets"]  # emptied, not deleted
    ut.drop("budgets", "budgets", *ME)
    assert ut.all_tables() == []
    make()  # the name is free again


def test_change_the_structure(db):
    make(rows=[{"borough": "Bronx", "amount": 5}])
    ut.alter("budgets", "add_column", *ME, column="year", kind="integer")
    ut.alter("budgets", "rename_column", *ME, column="amount", new_name="total")
    ut.alter("budgets", "drop_column", *ME, column="due")
    ut.alter("budgets", "describe", *ME, description="New\ntext")
    table = ut.alter("budgets", "rename", *ME, new_name="borough_budgets")
    assert table.columns == (("borough", "text"), ("total", "decimal"), ("paid", "boolean"), ("year", "integer"))
    assert table.description == "New text"
    assert ut.read_rows("borough_budgets")["rows"] == [
        {"id": 1, "borough": "Bronx", "total": 5, "paid": None, "year": None}]
    with pytest.raises(ut.NotFound):
        ut.read_rows("budgets")


def test_sorting_and_paging(db):
    make("t", [("n", "integer")], [{"n": n} for n in (3, None, 1, 2)])
    assert [r["n"] for r in ut.read_rows("t", sort="n", descending=True)["rows"]] == [3, 2, 1, None]
    assert [r["n"] for r in ut.read_rows("t", limit=2, offset=2)["rows"]] == [1, 2]
    with pytest.raises(ut.TableError):
        ut.read_rows("t", sort="n; DROP TABLE t")


# ---- safety ------------------------------------------------------------------------------
@pytest.mark.parametrize("call", [
    lambda: ut.drop("ut_secret", "ut_secret", "x", "admin"),
    lambda: ut.truncate("ut_secret", "ut_secret", "x", "admin"),
    lambda: ut.add_rows("ut_secret", [{"note": "x"}], "x", "admin"),
    lambda: ut.update_row("ut_secret", 1, {"note": "x"}, "x", "admin"),
    lambda: ut.delete_rows("ut_secret", [1], "x", "admin"),
    lambda: ut.alter("ut_secret", "drop_column", "x", "admin", column="note"),
    lambda: ut.read_rows("ut_secret"),
])
@pytest.mark.parametrize("registry_exists", [False, True])
def test_only_created_tables_can_be_reached(db, call, registry_exists):
    if registry_exists:
        make()
    with pytest.raises(ut.NotFound):
        call()
    with db.connect() as conn:
        assert conn.execute(sa.text("SELECT note FROM ut_secret")).scalar() == "keep"


@pytest.mark.parametrize("name", ["ut_secret", "orders", "dg_orders", "datagenie_messages", "pg_x", "Bad Name",
                                  'x"; DROP TABLE y', "select", "", "1abc"])
def test_bad_or_taken_table_names_are_refused(db, name):
    with pytest.raises(ut.TableError):
        make(name)


@pytest.mark.parametrize("columns", [[], [("id", "text")], [("a", "text"), ("a", "text")], [("a", "money")],
                                     [("order", "text")], [('a"b', "text")]])
def test_bad_columns_are_refused_and_leave_nothing_behind(db, columns):
    with pytest.raises(ut.TableError):
        make("t", columns)
    assert ut.all_tables() == []


def test_a_bad_value_names_the_row_and_changes_nothing(db):
    make("t", [("n", "integer")])
    with pytest.raises(ut.TableError, match=r"Row 2, n: expected a whole number, got '1.5'"):
        ut.add_rows("t", [{"n": 1}, {"n": "1.5"}], *ME)
    assert ut.count(ut.get("t")) == 0
    with pytest.raises(ut.TableError):
        make("half", [("n", "integer")], [{"n": "x"}])
    assert [t.name for t in ut.all_tables()] == ["t"]


@pytest.mark.parametrize("value", ["NaN", "Infinity", "9" * 30, "abc"])
def test_numbers_that_do_not_fit_are_refused(value):
    for kind in ("integer", "decimal"):
        with pytest.raises(ValueError):
            ut.convert(value, kind)


def test_emptying_and_deleting_need_the_typed_name(db):
    make(rows=[{"borough": "Bronx"}])
    for call in (ut.truncate, ut.drop):
        with pytest.raises(ut.TableError, match="type the table name"):
            call("budgets", "budget", *ME)
    assert ut.count(ut.get("budgets")) == 1


def test_only_the_owner_or_an_admin_can_change_a_table(db):
    make(owner="someone")
    for call in (lambda: ut.add_rows("budgets", [{"borough": "x"}], *ME), lambda: ut.drop("budgets", "budgets", *ME),
                 lambda: ut.truncate("budgets", "budgets", *ME),
                 lambda: ut.alter("budgets", "describe", *ME, description="x")):
        with pytest.raises(ut.NotAllowed):
            call()
    ut.drop("budgets", "budgets", "boss", "admin")


# ---- CSV ---------------------------------------------------------------------------------
def test_csv_becomes_a_typed_table(db):
    text = "\ufeffZip Code;Monthly Budget ($);Start;Active;id;Order\n00501;$1,200.50;2026-01-02;yes;7;a\n10001;3;2026-02-03;no;8;b\n"
    table = ut.create_from_csv("plan", text, "me")
    assert table.columns == (("zip_code", "text"), ("monthly_budget", "decimal"), ("start", "date"),
                             ("active", "boolean"), ("row_id", "integer"), ("order_name", "text"))
    assert ut.read_rows("plan")["rows"][0]["zip_code"] == "00501"  # leading zeros survive
    assert ut.append_csv("plan", "zip code,start\n10002,2026-03-01\n", *ME) == 1
    with pytest.raises(ut.TableError, match="not in plan: color"):
        ut.append_csv("plan", "zip_code,color\n1,red\n", *ME)


@pytest.mark.parametrize("text", ["", "\n\n", "a,b\n1,2,3\n"])
def test_unusable_csv_is_refused(text):
    with pytest.raises(ut.TableError):
        ut.parse_csv(text)


# ---- asking about them -------------------------------------------------------------------
def snapshot():
    def info(name, pk, *columns):
        return TableInfo(name, [ColumnInfo(c, t, False, c == pk) for c, t in columns], [pk], [], 5)
    return SchemaSnapshot({"zones": info("zones", "zone_code", ("zone_code", "TEXT"), ("zone_name", "TEXT")),
                           "visits": info("visits", "visit_id", ("visit_id", "INTEGER"), ("zone_code", "TEXT"))},
                          [("visits", "zone_code", "zones", "zone_code")], "v-old")


def test_created_tables_join_the_schema(db):
    make("zone_goals", [("zone_code", "text"), ("goal", "integer")], [{"zone_code": "a", "goal": 1}])
    make("zone_staff", [("zone_code", "text"), ("visit_id", "text"), ("zone", "text")])
    snap, layer = snapshot(), get_layer()
    before = snap.version
    layer.join_names["zone"] = "zones.zone_name"
    try:
        ut.merge_into(snap, layer)
    finally:
        del layer.join_names["zone"]
    assert snap.tables["zone_goals"].row_count == 1
    assert ("zone_goals", "zone_code", "zones", "zone_code") in snap.join_edges
    assert ("zone_staff", "zone_code", "zone_goals", "zone_code") in snap.join_edges
    assert ("zone_staff", "zone", "zones", "zone_name") in snap.join_edges
    assert not any(e[1] == "visit_id" for e in snap.join_edges)  # text cannot join an integer key
    assert snap.version != before and snap.version.endswith("-" + layer.digest)
    known = {t: set(i.column_names) for t, i in snap.tables.items()}
    ok = "SELECT z.zone_name, SUM(g.goal) FROM zone_goals g JOIN zones z ON g.zone_code = z.zone_code GROUP BY z.zone_name"
    assert validate_sql(ok, known, join_edges=snap.join_edges).ok
    assert validate_sql("DELETE FROM zone_goals", known, join_edges=snap.join_edges).code == "write_not_allowed"


def test_a_created_table_never_shadows_the_dataset(db):
    make("visits")
    snap = snapshot()
    ut.merge_into(snap, get_layer())
    assert snap.tables["visits"].column_names == ["visit_id", "zone_code"]


def test_questions_find_created_tables(db):
    make("borough_budgets", [("borough", "text"), ("yearly_amount", "decimal")])
    ut.merge_into(snapshot(), get_layer())
    assert ut.name_overlap("What is the budget for each borough?", "borough_budgets") >= 6
    assert ut.name_overlap("How many visits?", "borough_budgets") == 0
    assert ut.names_created_table("total yearly amount in the borough budget table") == "borough_budgets"
    assert ut.names_created_table("sum of borough_budgets") == "borough_budgets"
    assert ut.names_created_table("complaints by borough") is None


def test_personal_columns_are_hidden_from_chat_however_they_are_named(db):
    make("clients", [("name", "text"), ("owner_email", "text"), ("phone_2", "text"), ("emails_sent", "integer")])
    assert ut.chat_hidden_columns(ut.get("clients")) == ["owner_email", "phone_2", "emails_sent"]
    snap = snapshot()
    ut.merge_into(snap, get_layer())
    assert snap.tables["clients"].column_names == ["id", "name"]


def test_generated_sql_reads_a_created_table_but_cannot_write_it(db):
    from app.db import execute_readonly_sql
    make(rows=[{"borough": "Bronx", "amount": 5}])
    assert execute_readonly_sql("SELECT SUM(amount) AS total FROM budgets")["rows"] == [{"total": 5.0}]
    with pytest.raises(Exception):
        execute_readonly_sql("DELETE FROM budgets")
    assert ut.count(ut.get("budgets")) == 1


# ---- HTTP --------------------------------------------------------------------------------
def test_api_round_trip(db):
    from app.main import app
    client = TestClient(app)
    made = client.post("/api/tables", json={"name": "contacts", "columns": [{"name": "email"}, {"name": "age", "type": "integer"}]})
    assert made.status_code == 201 and made.json()["hidden_in_chat"] == ["email"]
    assert client.post("/api/tables", json={"name": "contacts", "columns": [{"name": "a"}]}).status_code == 400
    assert client.post("/api/tables/contacts/rows", json={"rows": [{"email": "a@b.c", "age": "4"}]}).json() == {"added": 1}
    assert client.patch("/api/tables/contacts/rows/1", json={"values": {"age": 5}}).json()["row"]["age"] == 5
    assert client.patch("/api/tables/contacts/rows/9", json={"values": {"age": 5}}).status_code == 404
    assert client.patch("/api/tables/contacts", json={"action": "rename", "new_name": "people"}).json()["name"] == "people"
    assert client.get("/api/tables/people/rows").json()["total"] == 1
    listed = client.get("/api/tables").json()
    assert listed["enabled"] and listed["tables"][0]["can_edit"]
    assert client.post("/api/tables/people/rows/delete", json={"ids": [1]}).json() == {"deleted": 1}
    assert client.post("/api/tables/people/truncate", json={"confirm": "x"}).status_code == 400
    assert client.post("/api/tables/people/drop", json={"confirm": "people"}).status_code == 200
    assert client.get("/api/tables/people/rows").status_code == 404


def test_api_can_be_switched_off(db, monkeypatch):
    from app.config import get_settings
    from app.main import app
    monkeypatch.setattr(get_settings(), "USER_TABLES_ENABLED", False)
    client = TestClient(app)
    assert client.get("/api/tables").json() == {"enabled": False, "tables": []}
    assert client.post("/api/tables", json={"name": "t", "columns": [{"name": "a"}]}).status_code == 403


def test_off_by_default_in_production(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "USER_TABLES_ENABLED", None)
    monkeypatch.setattr(get_settings(), "APP_ENV", "production")
    assert not ut.enabled()

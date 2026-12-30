"""Joins that count rows more than once, whatever the shape of the query (app/guardrails/cardinality.py)."""
import pytest
import sqlglot

from app.guardrails.cardinality import Table, check_cardinality

TABLES = {
    "requests": Table({"request_id", "day", "type_id", "zip", "hours"}, ("request_id",)),
    "types": Table({"type_id", "kind"}, ("type_id",)),
    "buildings": Table({"building_id", "zip", "area"}, ("building_id",)),
    "people": Table({"person_id", "crash_id"}, ("person_id",)),
    "vehicles": Table({"vehicle_id", "crash_id", "make"}, ("vehicle_id",)),
    "calendar": Table({"day", "year", "month", "month_start"}, ("day",)),
}


def check(sql, is_unique=None):
    return check_cardinality(sqlglot.parse_one(sql, read="postgres"), TABLES, is_unique)


AREAS = "(SELECT DISTINCT zip, area FROM buildings)"


@pytest.mark.parametrize("sql", [
    f"SELECT b.area, COUNT(*) FROM requests r JOIN {AREAS} b ON b.zip = r.zip GROUP BY b.area",
    f"WITH b AS {AREAS} SELECT b.area, COUNT(*) AS n FROM requests r JOIN b USING (zip) GROUP BY 1 ORDER BY n DESC",
    f"SELECT b.area, SUM(r.hours) FROM requests r, {AREAS} b WHERE b.zip = r.zip GROUP BY b.area",
    f"SELECT b.area, SUM(CASE WHEN r.hours > 5 THEN 1 ELSE 0 END) FROM requests r JOIN {AREAS} b ON b.zip = r.zip GROUP BY 1",
    "SELECT COUNT(*) FROM people p JOIN vehicles v ON v.crash_id = p.crash_id",
    # a total per type, repeated for every request of that type
    "SELECT SUM(t.n) FROM requests r JOIN (SELECT type_id, COUNT(*) AS n FROM requests GROUP BY type_id) t ON t.type_id = r.type_id",
    # inside a subquery
    f"SELECT x.area FROM (SELECT b.area, COUNT(*) AS n FROM requests r JOIN {AREAS} b ON b.zip = r.zip GROUP BY 1) x",
])
def test_repeated_rows_are_found(sql):
    found = check(sql)
    assert found is not None and found.inflated and "more than once" in found.message


@pytest.mark.parametrize("sql", [
    "SELECT t.kind, COUNT(*) FROM requests r JOIN types t ON t.type_id = r.type_id JOIN calendar c ON c.day = r.day GROUP BY 1",
    "SELECT c.month, COUNT(*) FROM requests r JOIN calendar c ON c.day = r.day::date WHERE c.year = 2026 GROUP BY 1",
    # one area per zip: grouped, or the main one picked with ROW_NUMBER
    "SELECT b.area, COUNT(*) FROM requests r JOIN (SELECT zip, MIN(area) AS area FROM buildings GROUP BY zip) b ON b.zip = r.zip GROUP BY 1",
    f"SELECT COUNT(*) FROM requests r JOIN {AREAS} b ON b.zip = r.zip AND b.area = 'Harlem'",
    # each side totalled first
    "SELECT a.zip, a.n, b.n FROM (SELECT zip, COUNT(*) AS n FROM requests GROUP BY zip) a JOIN (SELECT zip, COUNT(*) AS n FROM buildings GROUP BY zip) b ON b.zip = a.zip",
    "SELECT SUM(a.n), SUM(b.n) FROM (SELECT zip, COUNT(*) AS n FROM requests GROUP BY zip) a JOIN (SELECT zip, COUNT(*) AS n FROM buildings GROUP BY zip) b ON b.zip = a.zip",
    "SELECT 100.0 * COUNT(*) / t.n FROM requests r CROSS JOIN (SELECT COUNT(*) AS n FROM requests) t GROUP BY t.n",
    "SELECT COUNT(*) FROM requests r WHERE r.zip IN (SELECT zip FROM buildings)",
    "SELECT COUNT(*) FROM requests r WHERE EXISTS (SELECT 1 FROM buildings b WHERE b.zip = r.zip)",
    # shapes it does not understand are left alone
    "SELECT COUNT(*) FROM requests r JOIN mystery m ON m.zip = r.zip",
])
def test_correct_joins_are_left_alone(sql):
    assert check(sql) is None


def test_the_database_settles_what_the_keys_do_not():
    main = ("SELECT b.area, COUNT(*) FROM requests r JOIN (SELECT zip, area, ROW_NUMBER() OVER (PARTITION BY zip ORDER BY "
            "COUNT(*) DESC) AS k FROM buildings GROUP BY zip, area) b ON b.zip = r.zip AND b.k = 1 GROUP BY b.area")
    asked = []
    assert check(main, lambda sql: asked.append(sql) or True) is None
    assert asked and all("HAVING COUNT(*) > 1" in sql for sql in asked)
    assert check(main, lambda sql: False).inflated
    assert check(main, lambda sql: None) is None  # it could not say: no guess
    asked.clear()
    check("SELECT COUNT(*) FROM requests r JOIN types t ON t.type_id = r.type_id", lambda sql: asked.append(sql) or True)
    assert not asked, "declared keys are enough"


def test_a_distinct_count_over_overlapping_groups_is_a_note_not_an_error():
    found = check(f"SELECT b.area, COUNT(DISTINCT r.request_id) FROM requests r JOIN {AREAS} b ON b.zip = r.zip GROUP BY b.area")
    assert found is not None and not found.inflated and "several values of area" in found.message

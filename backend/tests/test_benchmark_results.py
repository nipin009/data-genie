from scripts.run_benchmark import compare_results


def test_result_comparison_checks_values_duplicates_and_order():
    actual = {"columns": ["name"], "rows": [{"name": "a"}, {"name": "b"}, {"name": "a"}]}
    reordered = {"columns": ["name"], "rows": [{"name": "b"}, {"name": "a"}, {"name": "a"}]}
    assert compare_results(actual, reordered)
    assert not compare_results(actual, reordered, ordered=True)
    assert not compare_results(actual, {"columns": ["name"], "rows": [{"name": "a"}, {"name": "b"}]})
    assert not compare_results(actual, {**actual, "truncated": True})
    assert not compare_results(actual, {**actual, "columns": ["other"]})


def test_golden_results_match_ignores_column_names_and_extra_columns():
    from decimal import Decimal
    from scripts.golden import results_match
    expected = {"columns": ["category_name", "total_revenue"],
                "rows": [{"category_name": "Beauty", "total_revenue": 372644.018},
                         {"category_name": "Toys", "total_revenue": 100.0}]}
    actual = {"columns": ["category_id", "category", "revenue"],
              "rows": [{"category_id": 2, "category": "toys", "revenue": Decimal("100.00")},
                       {"category_id": 1, "category": "Beauty", "revenue": 372644.02}]}
    assert results_match(actual, expected)
    assert not results_match(actual, expected, ordered=True)  # order differs


def test_golden_results_match_rejects_wrong_values_and_counts():
    from scripts.golden import results_match
    expected = {"columns": ["n"], "rows": [{"n": 116}]}
    assert not results_match({"columns": ["orders"], "rows": [{"orders": 117}]}, expected)
    assert not results_match({"columns": ["orders"], "rows": [{"orders": 116}, {"orders": 1}]}, expected)
    assert results_match({"columns": ["orders"], "rows": [{"orders": 116.0}]}, expected)


def test_golden_month_and_timestamp_values_normalize():
    from scripts.golden import results_match
    expected = {"columns": ["month", "n"], "rows": [{"month": "2025-01-01T00:00:00+00:00", "n": 3}]}
    assert results_match({"columns": ["m", "c"], "rows": [{"m": "2025-01", "c": 3}]}, expected)

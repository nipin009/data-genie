from scripts.run_benchmark import compare_results


def test_result_comparison_checks_values_duplicates_and_order():
    actual = {"columns": ["name"], "rows": [{"name": "a"}, {"name": "b"}, {"name": "a"}]}
    reordered = {"columns": ["name"], "rows": [{"name": "b"}, {"name": "a"}, {"name": "a"}]}
    assert compare_results(actual, reordered)
    assert not compare_results(actual, reordered, ordered=True)
    assert not compare_results(actual, {"columns": ["name"], "rows": [{"name": "a"}, {"name": "b"}]})
    assert not compare_results(actual, {**actual, "truncated": True})
    assert not compare_results(actual, {**actual, "columns": ["other"]})

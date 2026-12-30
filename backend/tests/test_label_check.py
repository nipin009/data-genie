"""Figures in an answer must be said about the row they come from (app/label_check.py)."""
import pytest

from app.agent import Tried, supported_part, unsupported
from app.label_check import mislabelled

ROWS = [{"borough_name": b, "month_start": m, "avg": v} for b, m, v in [
    ("Bronx", "2026-11-01", 14321.5), ("Bronx", "2026-12-01", 11897.67),
    ("Brooklyn", "2026-11-01", 20471.33), ("Brooklyn", "2026-12-01", 18029.0)]]
KINDS = [{"kind": "Unsafe Speed", "n": 2747}, {"kind": "Alcohol Involvement", "n": 2239}, {"kind": "TOYT", "n": 42487}]


@pytest.mark.parametrize("text, wrong", [
    ("In December 2026 the average was 11,897.67 in the Bronx and 18,029 in Brooklyn.", []),
    ("In December 2026 the average was 14,321.5 in the Bronx.", ["14,321.5"]),              # November's figure
    ("Brooklyn had 14,321.5 in November.", ["14,321.5"]),                                   # the Bronx's figure
    ("In December, the Bronx had 18,029 and Brooklyn 11,897.67.", ["18,029", "11,897.67"]),  # swapped
    ("From November to December, the Bronx fell from 14,321.5 to 11,897.67.", []),
    ("The Bronx peaked at 14,321.5.", []),
    ("The highest was 20,471.33.", []),                                                     # names nothing
])
def test_figures_belong_to_what_the_sentence_names(text, wrong):
    assert [m.figure for m in mislabelled(text, "", [ROWS])] == wrong


@pytest.mark.parametrize("text", [
    "There were 2,747 crashes attributed to unsafe speed, compared to 2,239 involving alcohol.",
    "Unsafe Speed caused 2,747 crashes; Toyota was in 42,487.",
])
def test_names_said_in_other_words_are_not_mix_ups(text):
    assert mislabelled(text, "", [KINDS]) == []


@pytest.mark.parametrize("text, missing", [
    ("It was 18,029.", []), ("About 18,000.", []), ("Roughly 20,500.", []), ("It was 11,898.", []),
    ("It was 18,100.33.", [18100.33]),  # within half a percent, but nobody measured it
    ("It was 18,061.", [18061.0]),
])
def test_a_number_is_held_to_the_digits_it_is_written_with(text, missing):
    assert unsupported(text, "", [Tried(1, "Q", result={"rows": ROWS, "columns": list(ROWS[0]), "truncated": False})]) == missing


def test_only_the_mixed_up_sentence_is_left_out():
    tried = [Tried(1, "Q", result={"rows": ROWS, "columns": list(ROWS[0]), "truncated": False})]
    text = "The Bronx had 11,897.67 in December. Brooklyn had 14,321.5."
    assert supported_part(text, "", tried) == "The Bronx had 11,897.67 in December."

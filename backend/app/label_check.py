"""Is each figure in an answer said about the right place, month or category?

A figure can be in the results and still be wrong: 18,354 is there, but in the row of Queens, not of Brooklyn. For
every figure this finds the rows that hold it, and compares the names in those rows with the names in the sentence.
It speaks up only when the sentence names something of the same kind and none of the rows holding the figure is it.
Figures that were worked out (differences, shares) are in no row and are left to the number check in ``agent``.
"""
import re
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

MONTHS = ("January February March April May June July August September October November December").split()
_MONTH = re.compile(r"\b(" + "|".join(MONTHS) + r")\b(?:\s+(\d{4}))?")
_RANGE = re.compile(r"\b(?:" + "|".join(MONTHS) + r")\b(?:\s+\d{4})?\s*(?:to|through|until|till|and|-|\u2013)\s*(?:"
                    + "|".join(MONTHS) + r")\b")
_FIGURE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?(?![\w])")
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$")


class Mislabelled(NamedTuple):
    figure: str
    said: str     # what the sentence names
    holds: str    # what the row with that figure is about


def _sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text) if s.strip()]


def _names(rows: Sequence[Dict[str, Any]]) -> Dict[str, Set[str]]:
    """Text columns that tell the rows apart, with their values."""
    out: Dict[str, Set[str]] = {}
    for column in rows[0]:
        values = {r.get(column) for r in rows if r.get(column) is not None}
        texts = {v for v in values if isinstance(v, str) and re.search(r"[A-Za-z]{2}", v) and not _DATE.match(v)}
        if len(texts) > 1 and len(texts) == len(values):
            out[column] = texts
    return out


def _mentioned(sentence: str, values: Set[str]) -> Set[str]:
    """The values named in the sentence; the longest first, so "Noise - Street" is not also "Noise"."""
    found, rest = set(), sentence
    for value in sorted(values, key=len, reverse=True):
        pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in value.split()) + r"(?!\w)"
        one_word = re.fullmatch(r"\w+", value) is not None
        for hit in re.finditer(pattern, rest, re.I):
            if one_word and hit.group(0).islower():
                continue  # "other", "open": an ordinary word, not the name
            found.add(value)
        if value in found:
            rest = re.sub(pattern, lambda m: " " * len(m.group(0)), rest, flags=re.I)
    return found


def _loosely(sentence: str, value: str, named: Set[str]) -> bool:
    """The value in other words: "Toyota" for TOYT, "alcohol" for Alcohol Involvement. Words that are another
    value's name do not count: Brooklyn is not a loose Bronx."""
    taken = {w for n in named for w in re.findall(r"\w+", n.lower())}
    words = [w for w in re.findall(r"[A-Za-z]{4,}", sentence) if w.lower() not in taken]
    for part in re.findall(r"[a-z]{3,}", value.lower()):
        if any(w.lower()[:3 if w[0].isupper() else 5] == part[:3 if w[0].isupper() else 5] for w in words):
            return True
    return False


def _month(value: Any, column: str) -> Optional[Tuple[str, Optional[str]]]:
    match = _DATE.match(str(value)) if value is not None else None
    if match and match.group(3) == "01":
        return MONTHS[int(match.group(2)) - 1], match.group(1)
    if "month" in column.lower() and isinstance(value, int) and 1 <= value <= 12:
        return MONTHS[value - 1], None
    return None


def _cells(row: Dict[str, Any]) -> List[Tuple[str, float]]:
    return [(c, float(v)) for c, v in row.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
            and not re.search(r"(?:^|_)(?:id|year|month|rank|code|zip)$", c, re.I)]


def _holds(row: Dict[str, Any], text: str) -> bool:
    digits = len(text.split(".")[1]) if "." in text else 0
    figure = abs(float(text.replace(",", "")))
    return any(abs(abs(v) - figure) <= 0.5 * 10 ** -digits + 1e-9 for _, v in _cells(row))


def mislabelled(answer: str, question: str, results: Sequence[Sequence[Dict[str, Any]]]) -> List[Mislabelled]:
    """Figures said about something else than their row. ``results``: the rows of each query that ran."""
    results = [r for r in results if r]
    names = [_names(rows) for rows in results]
    asked = {f.replace(",", "") for f in _FIGURE.findall(question)}
    out: List[Mislabelled] = []
    for sentence in _sentences(answer):
        spans = _RANGE.search(sentence) is not None  # "from March to June": the months in between are meant too
        said_months = set() if spans else {(m.group(1), m.group(2)) for m in _MONTH.finditer(sentence)}
        dated = [(m.start(2), m.end(2)) for m in _MONTH.finditer(sentence) if m.group(2)]
        for hit in _FIGURE.finditer(sentence):
            text = hit.group(0)
            plain = text.replace(",", "")
            if plain in asked or any(a <= hit.start() < b for a, b in dated) or abs(float(plain)) <= 12 and "." not in plain:
                continue
            fits, clash = False, None
            for rows, columns in zip(results, names):
                named = {c: _mentioned(sentence, values) for c, values in columns.items()}
                for row in (r for r in rows if _holds(r, text)):
                    wrong = next(((sorted(said), row[c]) for c, said in named.items()
                                  if said and row.get(c) is not None and row[c] not in said
                                  and not _loosely(sentence, row[c], said)), None)
                    if wrong is None and said_months:
                        month = next((m for m in (_month(v, c) for c, v in row.items()) if m), None)
                        if month and not any(month[0] == name and (not year or not month[1] or year == month[1])
                                             for name, year in said_months):
                            wrong = (sorted(name for name, _ in said_months), " ".join(filter(None, month)))
                    if wrong is None:
                        fits = True
                        break
                    clash = clash or wrong
                if fits:
                    break
            if not fits and clash:
                out.append(Mislabelled(text, " / ".join(clash[0]), str(clash[1])))
    return out + _swapped(answer, results, names)


def _swapped(answer: str, results: Sequence[Sequence[Dict[str, Any]]], names: List[Dict[str, Set[str]]]
             ) -> List[Mislabelled]:
    """"Bronx 20 and Queens 10" when it is the other way round: both names and both figures are in the sentence.

    Judged only for as many names as figures, each figure in one row, in the order they are written.
    """
    out: List[Mislabelled] = []
    for sentence in _sentences(answer):
        for rows, columns in zip(results, names):
            for column, values in columns.items():
                said = sorted((m.start(), v) for v in _mentioned(sentence, values)
                              for m in re.finditer(re.escape(v), sentence, re.I))
                figures = [(m.group(0), [r[column] for r in rows if r.get(column) is not None and _holds(r, m.group(0))])
                           for m in _FIGURE.finditer(sentence) if "," in m.group(0) or "." in m.group(0) or len(m.group(0)) > 2]
                figures = [(f, held) for f, held in figures if held]
                if len(said) < 2 or len(said) != len(figures) or any(len(set(held)) != 1 for _, held in figures):
                    continue
                order, told = [held[0] for _, held in figures], [v for _, v in said]
                if len(set(told)) == len(told) and sorted(order) == sorted(told) and order != told:
                    out += [Mislabelled(f, t, o) for (f, _), t, o in zip(figures, told, order) if t != o]
    return list(dict.fromkeys(out))

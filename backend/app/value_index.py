"""The values that really occur in the data, searchable by word.

People say "eateries with rats"; the data says violation 04K, "Evidence of rats or live rats ...". This index
answers "where does this word occur?" across every category-like text column, and "what does this filter really
match?" for a query, so a filter is chosen from what exists instead of guessed.

Built with one scan per table on first use, then kept for a day (a sync adds rows, rarely new kinds of value).
Tables people created are left out: their contents are private and change at any time.
"""
import difflib
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

import sqlglot.expressions as exp

from .config import get_settings
from .guardrails.policy import get_policy
from .logging_config import log

MAX_DISTINCT = 1000          # more distinct values than this is a name or an id, not a category
SMALL_TABLE_ROWS = 5000
_TTL = 24 * 3600.0
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KEYLIKE = re.compile(r"(^|_)(id|sk|key|zip|zip_code|postcode|uuid)$", re.I)
_WORD = re.compile(r"[a-z0-9]+")
# Words that say nothing about which value is meant.
_STOP = set("""a about after all am an and any are as at average be been before between both but by can city compare
compared could count day days did do does done each every few for from get gets getting give go going got had has have
high highest how i if in into is it its last least less list lot low lowest many me month months more most much my new
no not now number nyc of often on one or our out over people per percent percentage place places please quarter rate
record records recent row rows share show since so some such tell than that the their them there these they thing
things this those time times to today top total up us use used very was way we week weeks were what when where which
while who whose why will with within without year years yesterday york you your""".split())

Key = Tuple[str, str]
_lock = threading.Lock()
_index: Dict[Key, Dict[str, int]] = {}
_loaded_for: Optional[Tuple[str, Tuple[str, ...]]] = None
_loaded_at = 0.0


def clear() -> None:
    global _loaded_for
    with _lock:
        _loaded_for = None
        _index.clear()


def _columns(conn, snapshot) -> Dict[str, List[str]]:
    from .user_tables import described
    policy = get_policy()
    hidden = policy.sensitive_columns | policy.direct_identifier_columns
    distinct: Dict[Key, float] = {}
    postgres = conn.engine.dialect.name == "postgresql"
    if postgres:
        from sqlalchemy import text
        for row in conn.execute(text("SELECT tablename, attname, n_distinct FROM pg_stats "
                                     "WHERE schemaname = current_schema()")):
            distinct[(row[0], row[1])] = float(row[2])
    out: Dict[str, List[str]] = {}
    for name, table in snapshot.tables.items():
        if described(name) or not _IDENTIFIER.fullmatch(name):
            continue
        for column in table.columns:
            kind = str(column.type).upper()
            if not ("CHAR" in kind or "TEXT" in kind) or column.name.lower() in hidden \
                    or _KEYLIKE.search(column.name) or not _IDENTIFIER.fullmatch(column.name):
                continue
            n = distinct.get((name, column.name))
            small = 0 <= table.row_count <= SMALL_TABLE_ROWS
            if small or (n is not None and 0 < n <= MAX_DISTINCT) or (not postgres and table.row_count < 0):
                out.setdefault(name, []).append(column.name)
    return out


def _build(snapshot) -> Dict[Key, Dict[str, int]]:
    from sqlalchemy import text
    from .db import readonly_session
    built: Dict[Key, Dict[str, int]] = {}
    with readonly_session() as conn:
        wanted = _columns(conn, snapshot)
        postgres = conn.engine.dialect.name == "postgresql"
    for table, columns in wanted.items():
        try:
            with readonly_session() as conn:
                if postgres:
                    names = ", ".join(f'"{c}"' for c in columns)
                    sets = ", ".join(f'("{c}")' for c in columns)
                    rows = conn.execute(text(f'SELECT GROUPING({names}) AS g, {names}, COUNT(*) AS n FROM "{table}" '
                                             f"GROUP BY GROUPING SETS ({sets})")).fetchall()
                    for row in rows:
                        # GROUPING has a 0 bit for the one column this row groups by.
                        position = next(i for i in range(len(columns)) if not (row[0] >> (len(columns) - 1 - i)) & 1)
                        if row[position + 1] not in (None, ""):
                            built.setdefault((table, columns[position]), {})[str(row[position + 1])] = int(row[-1])
                else:
                    for column in columns:
                        rows = conn.execute(text(f'SELECT "{column}", COUNT(*) FROM "{table}" WHERE "{column}" IS NOT '
                                                 f'NULL GROUP BY 1 LIMIT {MAX_DISTINCT + 1}')).fetchall()
                        if len(rows) <= MAX_DISTINCT:
                            built[(table, column)] = {str(v): int(n) for v, n in rows if v != ""}
        except Exception as exc:  # one table's values are a help, never a requirement
            log.warning("value index skipped %s: %s", table, type(exc).__name__)
    return built


def load(snapshot) -> Dict[Key, Dict[str, int]]:
    """The index for this database, built when missing or a day old."""
    global _loaded_for, _loaded_at
    settings = get_settings()
    if settings.RESULT_CACHE_PER_PRINCIPAL:
        return {}  # row-level security: one person's values must not be shown to another
    wanted = (settings.DATABASE_URL, tuple(sorted(snapshot.tables)))
    with _lock:
        if _loaded_for != wanted or time.monotonic() - _loaded_at > _TTL:
            started = time.monotonic()
            _index.clear()
            _index.update(_build(snapshot))
            _loaded_for, _loaded_at = wanted, time.monotonic()
            log.info("value index: %d columns in %.1fs", len(_index), time.monotonic() - started)
        return dict(_index)


def _stem(word: str) -> str:
    for ending in ("ies", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[:-len(ending)] + ("y" if ending == "ies" else "")
    return word


def _finds(value_words: List[str], wanted: List[str], loose: bool) -> bool:
    def hit(w: str) -> bool:
        return any(v == w or _stem(v) == _stem(w) or (loose and len(w) >= 4 and v.startswith(_stem(w)))
                   for v in value_words)
    return all(hit(w) for w in wanted)


def _usual(values: Dict[str, int], hits: Dict[str, int]) -> List[str]:
    """The column's most common values, when the matches are a rare spelling of what is stored another way
    ("SUV" on 2 rows, "Station Wagon/Sport Utility Vehicle" on 89,000)."""
    if sum(hits.values()) * 100 >= sum(values.values()):
        return []
    return [v for v in sorted(values, key=lambda v: -values[v])[:8] if v not in hits]


def search(term: str, index: Dict[Key, Dict[str, int]], max_columns: int = 8) -> List[Dict[str, Any]]:
    """Columns holding values that contain every word of ``term``; whole words first, then beginnings of words."""
    wanted = _WORD.findall(term.lower())
    if not wanted:
        return []
    for loose in (False, True):
        found = []
        for (table, column), values in index.items():
            hits = {v: n for v, n in values.items() if _finds(_WORD.findall(v.lower()), wanted, loose)}
            if hits:
                found.append({"table": table, "column": column, "total": len(hits), "rows": sum(hits.values()),
                              "values": sorted(hits.items(), key=lambda kv: -kv[1])[:6],
                              "usual": _usual(values, hits)})
        if found:
            # A column where few values match says more than one where the word is everywhere.
            return sorted(found, key=lambda f: (f["total"] > 12, -f["rows"]))[:max_columns]
    return []


def close_words(term: str, index: Dict[Key, Dict[str, int]]) -> List[str]:
    """Spellings used in the data that are close to a word that was not found ("mould" -> "mold")."""
    vocabulary = {w for values in index.values() for v in values for w in _WORD.findall(v.lower()) if len(w) > 3}
    return difflib.get_close_matches(term.lower(), vocabulary, n=3, cutoff=0.8)


def _short(value: str) -> str:
    return value if len(value) <= 110 else value[:107] + "..."


def _lines(found: Iterable[Dict[str, Any]], sizes: Dict[str, int]) -> List[str]:
    out = []
    for f in found:
        counted = sizes.get(f["table"], 0) > SMALL_TABLE_ROWS
        values = "; ".join(f"'{_short(v)}'" + (f" ({n:,} rows)" if counted else "") for v, n in f["values"])
        more = f"; and {f['total'] - len(f['values'])} more" if f["total"] > len(f["values"]) else ""
        usual = f" [rare here; the usual values are: {'; '.join(_short(v) for v in f['usual'])}]" \
            if counted and f["usual"] else ""
        out.append(f"  {f['table']}.{f['column']}: {values}{more}{usual}")
    return out


def describe(term: str, snapshot) -> str:
    """What the data holds for a word, as text for the model."""
    index = load(snapshot)
    sizes = {n: t.row_count for n, t in snapshot.tables.items()}
    found = search(term, index)
    if found:
        return f"'{term}' occurs in:\n" + "\n".join(_lines(found, sizes))
    close = [w for w in close_words(term, index)] if " " not in term.strip() else []
    if close:
        lines = [line for w in close[:2] for line in _lines(search(w, index, 3), sizes)]
        return f"'{term}' occurs nowhere; the data spells it {' or '.join(close[:2])}:\n" + "\n".join(lines)
    return (f"'{term}' occurs in no category column. (Names of streets, restaurants, buildings and contractors are not "
            "listed here: use ILIKE in a query for those.)")


def for_question(question: str, snapshot, max_lines: int = 14) -> str:
    """Values matching the question's own words, looked up before the model is asked anything."""
    index = load(snapshot)
    sizes = {n: t.row_count for n, t in snapshot.tables.items()}
    tables = {_stem(w) for name in snapshot.tables for w in name.lower().split("_")}
    out: List[str] = []
    for word in dict.fromkeys(_WORD.findall(question.lower())):
        if len(word) < 3 or word.isdigit() or word in _STOP or _stem(word) in tables:
            continue
        found = [f for f in search(word, index, 4) if f["total"] <= 12]
        if not found:
            close = close_words(word, index)
            found = search(close[0], index, 2) if close else []
        if found and len(out) < max_lines:
            out += [f"{word}:"] + _lines(found[:3], sizes)
    return "\n".join(out)


LEFT_OUT = "Incomplete list:"  # starts a note that is worth one more look
STRAY = "Too broad:"  # starts a note that must be dealt with before answering


def _stray(pattern: str, hits: List[str]) -> List[str]:
    """Values caught by accident: LIKE '%rat%' wants rats and also finds "temperature".

    Only when other values do have a word that starts that way; '%cycle%' for Motorcycle and Bicycle is meant.
    """
    word = pattern.strip("%")
    if not re.fullmatch(r"[A-Za-z]{2,}", word) or not pattern.startswith("%"):
        return []
    inside = [v for v in hits if not re.search(r"(?<![A-Za-z])" + word, v, re.I)]
    return inside if len(inside) < len(hits) else []


def _left_out(listed: List[str], values: Dict[str, int], any_case: bool) -> Tuple[str, List[str]]:
    """The word a hand-written list of spellings has in common, and the values with that word it does not name."""
    if len(listed) < 3:
        return "", []
    words = {w for v in listed for w in re.findall(r"[a-z]{3,}", v.lower())}
    shared = [w for w in words if all(w in v.lower() for v in listed)]
    if not shared:
        return "", []
    word = max(shared, key=len)
    named = {v.lower() for v in listed} if any_case else set(listed)
    missed = [v for v in values if word in v.lower() and (v.lower() if any_case else v) not in named]
    return word, sorted(missed, key=lambda v: -values[v])


def _around(value: str, pattern: str) -> str:
    """The word that was hit, which says more than the start of a long text."""
    found = re.search(r"[A-Za-z]*" + re.escape(pattern.strip("%")) + r"[A-Za-z]*", value, re.I)
    return found.group(0) if found else _short(value)


def filter_notes(tree: Optional[exp.Expression], snapshot) -> List[str]:
    """What each text filter of a query really matches: values that do not exist, and patterns that match too much."""
    if tree is None:
        return []
    index = load(snapshot)
    aliases = {(t.alias_or_name or "").lower(): t.name.lower() for t in tree.find_all(exp.Table)}
    used = set(aliases.values())

    def values_of(column: exp.Expression) -> Optional[Tuple[str, Dict[str, int]]]:
        while isinstance(column, (exp.Lower, exp.Upper, exp.Trim, exp.Paren)):
            column = column.this
        if not isinstance(column, exp.Column):
            return None
        table = aliases.get((column.table or "").lower())
        for (t, c), values in index.items():
            if c.lower() == column.name.lower() and (t.lower() == table if table else t.lower() in used):
                return f"{t}.{c}", values
        return None

    notes: List[str] = []
    for node in tree.find_all(exp.EQ, exp.In, exp.Like, exp.ILike):
        target = values_of(node.this)
        if target is None:
            continue
        name, values = target
        if isinstance(node, (exp.Like, exp.ILike)):
            if not isinstance(node.expression, exp.Literal):
                continue
            pattern = str(node.expression.this)
            # "%" and "_" are escaped back from their literal form.
            regex = re.compile("".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in pattern),
                               re.S | (re.I if isinstance(node, exp.ILike) or not isinstance(node.this, exp.Column) else 0))
            hits = sorted((v for v in values if regex.fullmatch(v)), key=lambda v: -values[v])
            shown = "; ".join(f"'{_short(v)}'" for v in hits[:8]) + (f"; and {len(hits) - 8} more" if len(hits) > 8 else "")
            stray = _stray(pattern, hits)
            if stray:
                notes.append(f"{STRAY} {name} LIKE '{pattern}' also matches {len(stray)} value{'' if len(stray) == 1 else 's'} "
                             "that only contain those letters inside another word: "
                             + "; ".join(f"'{_around(v, pattern)}'" for v in stray[:4]))
            notes.append(f"{name} LIKE '{pattern}' matches {len(hits)} value{'' if len(hits) == 1 else 's'}"
                         + (f": {shown}" if hits else ""))
            continue
        wanted = [node.expression] if isinstance(node, exp.EQ) else list(node.expressions)
        listed = [str(i.this) for i in wanted if isinstance(i, exp.Literal) and i.is_string]
        word, missed = _left_out(listed, values, not isinstance(node.this, exp.Column))
        if missed:
            notes.append(f"{LEFT_OUT} {name}: your list leaves out {len(missed)} other value{'' if len(missed) == 1 else 's'} with "
                         f"\"{word}\": {'; '.join(_short(v) for v in missed[:12])}. Add those that are meant too.")
        folded = {v.lower() for v in values} if not isinstance(node.this, exp.Column) else set(values)
        for item in wanted:
            if isinstance(item, exp.Literal) and item.is_string and str(item.this) not in folded:
                near = difflib.get_close_matches(str(item.this).lower(), [v.lower() for v in values], n=4, cutoff=0.5)
                near = [v for v in values if v.lower() in near]
                known = near or sorted(values, key=lambda v: -values[v])[:6]
                notes.append(f"{name} has no value '{item.this}'. "
                             f"{'Closest' if near else 'Common'} values: {'; '.join(_short(v) for v in known)}")
    return list(dict.fromkeys(notes))

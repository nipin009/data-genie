"""Scope gate: is a question actually about the connected data?

A small local model mislabels intent often enough to matter (it has labelled
"Hi" as a data question and "how many campaigns do we have" as a schema
request). The gate checks every label against the live schema vocabulary
before the label is acted on:

- a question with no link to any table, column, metric, synonym or known
  business value never reaches SQL generation;
- a "schema_request" label needs explicit metadata words (table, column, ...);
- obviously unrelated requests (jokes, weather, coding help, general
  knowledge) are answered without calling the model at all.

The vocabulary is derived from the live schema snapshot, the semantic catalog
and the metric layer, so it follows schema changes without hand-maintained
lists.
"""
import difflib
import re
import threading
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set

# Column-name fragments that say nothing about the business domain on their
# own ("what is your name", "what type of music").
_GENERIC_TOKENS = {
    "id", "at", "is", "to", "of", "on", "in", "by", "the", "a", "an", "and", "or", "for", "per",
    "name", "code", "type", "status", "date", "created", "updated", "flag", "pct", "value", "key",
    "notes", "note", "description", "level", "number", "total", "amount", "count", "price",
    "first", "last", "current", "new", "old", "parent", "display", "whether", "one", "five",
    "time", "timestamp", "day", "days", "month", "year", "service", "provided",
    "average", "avg", "mean", "rate", "monthly", "star", "sum", "max", "min", "active", "net",
    "gross", "top", "best", "income", "collected", "given", "after", "without", "never", "received",
}
# Ordinary English function words and request verbs. Schema text (column names,
# descriptions, sentence-like enum values) contains them too, so on their own they
# must never make a question look like it is about the data
# ("Write a Python function that sorts a list").
_GENERIC_TOKENS |= {
    "that", "this", "these", "those", "there", "their", "they", "them", "then", "than", "what", "which",
    "who", "whom", "whose", "when", "where", "why", "how", "with", "from", "into", "onto", "about", "over",
    "under", "between", "each", "every", "all", "any", "some", "not", "but", "are", "was", "were", "been",
    "have", "has", "had", "does", "did", "can", "could", "would", "should", "will", "shall", "may", "might",
    "you", "your", "our", "ours", "its", "his", "her", "she", "him", "please", "list", "show", "give", "get",
    "tell", "write", "make", "find", "want", "need", "like", "just", "also", "only", "more", "less", "much",
    "many", "very", "out", "off", "own", "same", "other", "such", "work", "use", "used", "using",
}
_PHRASE_WORDS = 3  # enum values longer than this are matched as whole phrases, not word by word

# Words that make a request analytical even when the subject is unclear:
# "how did we do last month?" deserves a clarification, not a refusal.
_ANALYTIC_CUES = re.compile(
    r"\b(how many|how much|total|sum|average|avg|mean|median|count|number of|trend|top \d+|top|"
    r"highest|lowest|best|worst|most|least|compare|comparison|breakdown|growth|share|percent|"
    r"rate|ratio|last (?:week|month|quarter|year)|this (?:week|month|quarter|year)|ytd|mtd|"
    r"per (?:day|week|month|year)|by (?:month|week|year|day))\b"
)

# Requests that are clearly not about business data. Matched only when the
# question has no schema grounding ("python sales report" stays in scope).
_UNRELATED = re.compile(
    r"\b(joke|poem|story|song|lyrics|weather|forecast for|recipe|movie|film|sports? score|"
    r"capital of|president|prime minister|translate|write (?:me )?(?:a|an|some)? ?(?:code|essay|email|letter)|"
    r"python|javascript|java\b|c\+\+|html|css|leetcode|homework|meaning of life|"
    r"who (?:is|was|are) (?!our|my|the top|the best)|what is the time|tell me about yourself)\b"
)

_vocab_lock = threading.Lock()
_vocab_cache: Dict[str, FrozenSet[str]] = {}


def _stem(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith(("ses", "xes", "ches", "shes")):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z][a-z0-9]*", (text or "").lower())


def build_vocabulary(table_names: Sequence[str], columns: Dict[str, Sequence[str]],
                     extra_terms: Iterable[str] = (), prefix: str = "") -> FrozenSet[str]:
    vocab: Set[str] = set()

    def add(text: str) -> None:
        for tok in _tokens(text.replace("_", " ")):
            stem = _stem(tok)
            if stem not in _GENERIC_TOKENS and len(stem) >= 3:
                vocab.add(stem)

    for name in table_names:
        add(name[len(prefix):] if prefix and name.startswith(prefix) else name)
        for col in columns.get(name, ()):
            add(col)
    for term in extra_terms:
        words = _tokens(str(term))
        if len(words) > _PHRASE_WORDS:
            # A sentence-like value ("Not the product that was ordered"): its
            # words are not business vocabulary; the exact value is still
            # matched as a phrase by grounding_terms via the known values.
            continue
        add(term)
    return frozenset(vocab)


def schema_vocabulary(snapshot) -> Optional[FrozenSet[str]]:
    """Vocabulary for the live snapshot, cached per schema version.

    Returns None (scope gate off) when no reflected tables are available.
    """
    if not getattr(snapshot, "tables", None):
        return None
    version = getattr(snapshot, "version", "") or str(id(snapshot))
    with _vocab_lock:
        cached = _vocab_cache.get(version)
    if cached is not None:
        return cached
    from ..config import get_settings
    prefix = get_settings().TABLE_PREFIX or ""
    names = list(snapshot.tables)
    columns = {n: [c.name for c in snapshot.tables[n].columns] for n in names}
    extra: List[str] = []
    # Business vocabulary comes from the semantic layer: table synonyms, enum
    # values, metric names and metric synonyms.
    from ..semantic_layer import get_layer
    extra.extend(get_layer().domain_terms())
    vocab = build_vocabulary(names, columns, extra, prefix)
    with _vocab_lock:
        _vocab_cache.clear()
        _vocab_cache[version] = vocab
    return vocab


def _known_values() -> Set[str]:
    """Lower-cased business values already loaded by entity resolution."""
    try:
        from ..entity_resolution import _value_cache
    except Exception:
        return set()
    out: Set[str] = set()
    for values in list(_value_cache.values()):
        for v in values:
            text = str(v).strip().lower()
            if 3 <= len(text) <= 40:
                out.add(text)
    return out


def grounding_terms(question: str, vocab: FrozenSet[str], check_values: bool = True) -> List[str]:
    """Schema terms the question refers to (exact, plural-insensitive or a close typo)."""
    hits: List[str] = []
    for tok in _tokens(question):
        stem = _stem(tok)
        if stem in _GENERIC_TOKENS or len(stem) < 3:
            continue
        if stem in vocab:
            hits.append(stem)
            continue
        if len(stem) >= 5:
            close = difflib.get_close_matches(stem, vocab, n=1, cutoff=0.84)
            if close:
                hits.append(close[0])
    if not hits and check_values:
        q = " " + " ".join(_tokens(question)) + " "
        for value in _known_values():
            if f" {value} " in q:
                hits.append(value)
                break
    return hits


def is_grounded(question: str, vocab: FrozenSet[str]) -> bool:
    return bool(grounding_terms(question, vocab))


def has_analytic_cue(question: str) -> bool:
    return bool(_ANALYTIC_CUES.search((question or "").lower()))


def looks_unrelated(question: str) -> bool:
    return bool(_UNRELATED.search((question or "").lower()))


def data_domains(table_names: Sequence[str], prefix: str = "", limit: int = 12) -> List[str]:
    """Readable names of the available datasets, for out-of-scope replies."""
    out = []
    for n in sorted(table_names):
        logical = n[len(prefix):] if prefix and n.startswith(prefix) else n
        out.append(logical.replace("_", " "))
    return out[:limit]

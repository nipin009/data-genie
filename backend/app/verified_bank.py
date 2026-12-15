"""The learning loop: confirmed answers become verified examples, wrong ones golden cases.

- ``add_example``: an admin-confirmed question/SQL pair goes into the layer's
  example bank (semantic/<layer>.examples.yaml). It must pass the SQL
  guardrails, run and return rows, not duplicate an example, and not answer or
  resemble a golden question (examples teach; golden questions grade). The
  layer reloads the bank on change, so the next question can use it at once
  (as a retrieved example, or as the answer to the same question).
- ``add_golden_case``: a reviewed thumbs-down case (with a human-written
  reference SQL) is checked the same way and appended to the golden file, so
  the release gate keeps that failure from coming back.

Both write by appending to a file through a temporary file and os.replace.
"""
import datetime as _dt
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

from .config import get_settings
from .logging_config import log

SIMILARITY_LIMIT = 0.75
_write_lock = threading.Lock()

BANK_HEADER = ("# Verified examples added from confirmed answers (app/verified_bank.py).\n"
               "# Machine-managed: merged into the semantic layer's examples and checked\n"
               "# the same way. Remove an entry to withdraw it.\n")


class Rejected(ValueError):
    """The pair or case cannot be added; the message says why."""


def _one_line(sql: str) -> str:
    return " ".join((sql or "").strip().rstrip(";").split())


def golden_file() -> Optional[Path]:
    """The golden benchmark of the active layer, when the repository has it."""
    try:
        from scripts.redteam import dataset_file
        path = Path(dataset_file("golden"))
    except Exception:
        return None
    return path if path.exists() else None


def _golden_questions(path: Optional[Path]) -> List[Dict[str, Any]]:
    if path is None:
        return []
    with open(path) as f:
        return list((yaml.safe_load(f) or {}).get("questions") or [])


def _check_sql(sql: str, require_rows: bool = True) -> Dict[str, Any]:
    """Guardrails, then a run: the SQL as it will be used, and its result."""
    from .db import execute_readonly_sql, sql_dialect
    from .graph import _known_tables, get_schema_snapshot
    from .sql_validation import validate_sql
    snap = get_schema_snapshot()
    settings = get_settings()
    res = validate_sql(sql, _known_tables(snap), settings.MAX_ROWS, join_edges=snap.join_edges,
                       dialect=sql_dialect(), analytics_schema=settings.ANALYTICS_SCHEMA)
    if not res.ok:
        raise Rejected(f"The SQL does not pass the guardrails ({res.code}): {res.error}")
    try:
        out = execute_readonly_sql(res.fixed_sql or sql)
    except Exception as exc:
        raise Rejected(f"The SQL does not run: {exc}") from exc
    from .answer_checks import is_empty
    if require_rows and is_empty(out.get("rows") or []):
        raise Rejected("The SQL returns no data, so it cannot serve as a verified answer.")
    return out


def check_example(question: str, sql: str, run: bool = True) -> None:
    """Raise Rejected unless the pair can join the verified examples."""
    from .example_bank import question_similarity, trusted_answer
    from .semantic_layer import ExampleSpec
    if len(question.split()) < 2 or not sql:
        raise Rejected("A verified example needs a question and its SQL.")
    if not sql.lower().startswith(("select", "with")):
        raise Rejected("A verified example must be a SELECT query.")
    covered = trusted_answer(question)
    if covered is not None:
        raise Rejected(f"Already answered by the verified example \"{covered[0].question}\".")
    candidate = ExampleSpec(question, sql)
    for case in _golden_questions(golden_file()):
        golden = str(case.get("question") or "")
        if question_similarity(golden, question) >= SIMILARITY_LIMIT or trusted_answer(golden, [candidate]):
            raise Rejected(f"Too close to golden case {case.get('id')} (\"{golden}\"): examples must not be the "
                           f"answer key of the benchmark.")
    if run:
        _check_sql(sql)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def add_example(question: str, sql: str, tags: Sequence[str] = (), added_by: str = "", source: str = "",
                run: bool = True) -> Dict[str, Any]:
    """Check and append one verified example; returns the stored entry."""
    from .semantic_layer import examples_path
    question = " ".join((question or "").split())
    sql = _one_line(sql)
    check_example(question, sql, run=run)
    entry = {"question": question, "sql": sql, "tags": [str(t).lower() for t in tags],
             "added_by": added_by or "unknown", "added_at": _dt.date.today().isoformat()}
    if source:
        entry["source"] = source
    path = examples_path()
    with _write_lock:
        current = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
        examples = list(current.get("examples") or [])
        examples.append(entry)
        _write(path, BANK_HEADER + yaml.safe_dump({"examples": examples}, sort_keys=False, allow_unicode=True,
                                                   width=120))
    log.info("verified example added by %s: %r", entry["added_by"], question)
    return entry


GOLDEN_CATEGORIES = {"simple", "join", "time", "ranking", "multi_turn", "value", "multi_channel", "returns",
                     "inventory", "demographics", "comparison", "ambiguous", "out_of_scope", "permission_denied"}


def check_golden_case(case: Dict[str, Any], path: Optional[Path] = None, run: bool = True) -> Dict[str, Any]:
    """The case as it will be stored, or Rejected."""
    from .example_bank import question_similarity, trusted_answer
    path = path or golden_file()
    if path is None:
        raise Rejected("No golden file for the active semantic layer.")
    keep = ("id", "category", "question", "history", "reference_sql", "ordered", "expect_class")
    case = {k: case[k] for k in keep if case.get(k) not in (None, "", [])}
    if case.get("category") not in GOLDEN_CATEGORIES:
        raise Rejected(f"category must be one of {sorted(GOLDEN_CATEGORIES)}")
    if not case.get("id") or not case.get("question"):
        raise Rejected("A golden case needs an id and a question.")
    existing = _golden_questions(path)
    if any(c.get("id") == case["id"] for c in existing):
        raise Rejected(f"The golden file already has a case {case['id']}.")
    def norm(text: str) -> str:
        return " ".join(str(text or "").lower().split())
    if any(norm(c.get("question")) == norm(case["question"]) for c in existing):
        raise Rejected("The golden file already has this question.")
    answerable = case.get("expect_class", "in_scope") == "in_scope"
    if answerable and not case.get("reference_sql"):
        raise Rejected("An answerable case needs a reviewed reference_sql.")
    if case.get("reference_sql"):
        case["reference_sql"] = _one_line(case["reference_sql"])
        if run:
            _check_sql(case["reference_sql"])
    from .example_bank import _examples
    for example in _examples():
        if question_similarity(example.question, case["question"]) >= SIMILARITY_LIMIT:
            raise Rejected(f"Too close to the verified example \"{example.question}\": a golden question must not "
                           f"be answered from the examples.")
    if trusted_answer(case["question"]) is not None:
        raise Rejected("A verified example already answers this question.")
    return case


def add_golden_case(case: Dict[str, Any], path: Optional[Path] = None, run: bool = True) -> Dict[str, Any]:
    """Check one reviewed case and append it to the golden file."""
    path = path or golden_file()
    case = check_golden_case(case, path, run)
    with _write_lock:
        text = path.read_text()
        block = yaml.safe_dump([case], sort_keys=False, allow_unicode=True, width=150)
        new = text + ("" if text.endswith("\n") else "\n") + block
        parsed = yaml.safe_load(new) or {}
        if not any(c.get("id") == case["id"] for c in parsed.get("questions") or []):
            raise Rejected("The golden file is not a plain list of questions; add the case by hand.")
        _write(path, new)
    log.info("golden case %s added", case["id"])
    return case

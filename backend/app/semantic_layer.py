"""Per-deployment semantic layer, loaded from YAML.

Everything domain-specific lives in one versioned file (``SEMANTIC_LAYER_PATH``,
default ``backend/semantic/default.yaml``), never in code:

- ``domain``: wording for help and out-of-scope replies, and example questions;
- ``time``: business time zone and the default date column for "last month";
- ``tables``: approved tables, column descriptions, synonyms and enum values.
  With ``column_policy: catalog`` (the default) only listed columns are visible
  to the agent and to generated SQL; new database columns stay hidden until
  someone approves them here;
- ``metrics``: governed formulas, the only definitions the agent may use;
- ``legacy_rules``: enables the hand-written retail parsing rules in
  ``query_spec`` for the bundled demo schema only.

Table names in the file are logical; the physical name is TABLE_PREFIX + name.
The file is validated against the live schema on every snapshot load (see
``validate_against``); with ``SEMANTIC_STRICT`` a mismatch fails readiness.
"""
import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Dict, FrozenSet, List, Optional, Set, Tuple

import yaml

from .config import get_settings
from .logging_config import log

if TYPE_CHECKING:  # pragma: no cover
    from .semantic_model import SemanticModel

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "semantic" / "default.yaml"


class SemanticLayerError(ValueError):
    """The semantic layer file is malformed or does not match the database."""


@dataclass(frozen=True)
class TableSpec:
    name: str  # logical
    description: str = ""
    columns: Dict[str, str] = field(default_factory=dict)
    enums: Dict[str, List[str]] = field(default_factory=dict)
    synonyms: Tuple[str, ...] = ()
    # column -> stored value -> phrases people use for it ("widowed" -> "W",
    # "Texas" -> "TX"). Used by live value linking; phrases are lower case.
    value_synonyms: Dict[str, Dict[str, Tuple[str, ...]]] = field(default_factory=dict)
    # Text columns whose values are never linked from a question ("by street" must
    # not become location_type = 'Street'); the model can still filter on them.
    unlinked: FrozenSet[str] = frozenset()


@dataclass(frozen=True)
class MetricSpec:
    name: str
    description: str
    expression: str
    tables: Tuple[str, ...]  # logical
    synonyms: Tuple[str, ...] = ()
    supersedes: Tuple[str, ...] = ()
    unit: str = ""


@dataclass(frozen=True)
class ExampleSpec:
    question: str
    sql: str
    tags: Tuple[str, ...] = ()


@dataclass(frozen=True)
class DomainSpec:
    name: str = "Data Genie"
    subject: str = "your business data"
    summary: str = ""
    example_questions: Tuple[str, ...] = ()


@dataclass(frozen=True)
class TimeSpec:
    timezone: str = "UTC"
    default_table: str = ""  # logical
    default_column: str = ""
    # Fixed "today" for a historical dataset (e.g. a benchmark whose sales end in
    # 2003): relative dates resolve from it and the model is told to use it.
    as_of: str = ""
    # Data that keeps growing: "today" is the clock, and the model is told the date.
    live: bool = False


@dataclass
class SemanticLayer:
    version: str
    digest: str
    domain: DomainSpec
    time: TimeSpec
    column_policy: str
    tables: Dict[str, TableSpec]
    metrics: List[MetricSpec]
    legacy_rules: bool = False
    examples: List[ExampleSpec] = field(default_factory=list)
    disabled_metrics: List[str] = field(default_factory=list)
    rejected_examples: List[str] = field(default_factory=list)
    # Short dataset-specific SQL guidance passed to the model with the schema.
    guidance: Tuple[str, ...] = ()
    # Phrases that sound personal but are public in this dataset ("zip code" of a
    # city complaint), so the personal-data request check ignores them.
    public_terms: Tuple[str, ...] = ()
    public_unless_personal: Tuple[str, ...] = ()  # public for places, personal when the question is about someone
    # Everyday column names -> table.column they join to, for tables people create.
    join_names: Dict[str, str] = field(default_factory=dict)
    # Enforced rules: when a question matches ``when``, the SQL must match
    # ``require`` (and must not match ``forbid``), else it goes back for repair
    # with ``message``. Guidance is advice to the model; checks are verified.
    checks: Tuple["SqlCheck", ...] = ()
    # Governed facts, dimensions and measures the SQL compiler builds from (app/semantic_model.py).
    model: Optional["SemanticModel"] = None
    _specific: Optional[FrozenSet[str]] = field(default=None, repr=False, compare=False)

    # -- naming -------------------------------------------------------------
    @staticmethod
    def physical(logical: str) -> str:
        return f"{get_settings().TABLE_PREFIX or ''}{logical}"

    @staticmethod
    def logical(physical: str) -> str:
        prefix = get_settings().TABLE_PREFIX or ""
        return physical[len(prefix):] if prefix and physical.startswith(prefix) else physical

    def table(self, physical_or_logical: str) -> Optional[TableSpec]:
        return self.tables.get(self.logical(physical_or_logical)) or self.tables.get(physical_or_logical)

    def default_time(self) -> Optional[Tuple[str, str]]:
        """(physical table, column) used for calendar phrases, if configured."""
        if self.time.default_table and self.time.default_column:
            return self.physical(self.time.default_table), self.time.default_column
        return None

    def prompt_notes(self) -> str:
        """Dataset notes for the SQL prompt: the as-of date and the layer's guidance."""
        lines = []
        if self.time.as_of:
            lines.append(f"- Today, for this data, is {self.time.as_of}. Resolve relative dates (last year, last "
                         f"month, recent) from that date with literal values; never use CURRENT_DATE or NOW(). "
                         f"Only when the question names a period: with no period, use ALL the data and add no "
                         f"date filter.")
        elif self.time.live:
            from .timeutil import today
            lines.append(f"- Today is {today().isoformat()} and the data is updated daily. Resolve relative dates "
                         f"(yesterday, last month, this year) from today with literal date values; never use "
                         f"CURRENT_DATE or NOW(). With no period named, use ALL the data and add no date filter.")
        lines.extend(f"- {g}" for g in self.guidance)
        return ("DATA NOTES:\n" + "\n".join(lines)) if lines else ""

    def active_examples(self) -> List[ExampleSpec]:
        return [e for e in self.examples if e.question not in self.rejected_examples]

    def active_metrics(self) -> List[MetricSpec]:
        return [m for m in self.metrics if m.name not in self.disabled_metrics]

    def visible_columns(self, physical: str, reflected: List[str]) -> List[str]:
        """Columns of a reflected table the agent may see under the column policy."""
        spec = self.table(physical)
        if self.column_policy == "all" or spec is None:
            return list(reflected) if self.column_policy == "all" else []
        return [c for c in reflected if c in spec.columns]

    def domain_terms(self) -> List[str]:
        """Business vocabulary for scope checks: synonyms, metric words, enum values."""
        terms: List[str] = []
        for t in self.tables.values():
            terms.extend(t.synonyms)
            for values in t.enums.values():
                terms.extend(values)
        for m in self.active_metrics():
            terms.append(m.name)
            terms.extend(m.synonyms)
        return terms

    def specific_terms(self) -> FrozenSet[str]:
        """Words that pin a question to one column concept: distinctive words of
        column names and declared enum values ("preferred", "condo", "marital").

        Generic words (customer, sales, number, date, total ...) and table-name
        words are excluded, so "how are we doing" or "give me the numbers" never
        look specific. Used to overrule a needless clarification request.
        """
        if self._specific is not None:
            return self._specific
        generic = set(_GENERIC_TERMS)
        for name in self.tables:
            generic.update(re.findall(r"[a-z]+", name.lower()))
        terms: Set[str] = set()
        for spec in self.tables.values():
            for column in spec.columns:
                parts = re.findall(r"[a-z]+", column.lower())
                # drop a short table prefix such as c_, cd_, ss_, web_
                if len(parts) > 1 and len(parts[0]) <= 4 and column.lower().startswith(parts[0] + "_"):
                    parts = parts[1:]
                terms.update(p for p in parts if len(p) > 3 and p not in generic)
            for values in spec.enums.values():
                for value in values:
                    text = str(value).strip().lower()
                    if len(text) > 3 and not text.isdigit() and text not in generic:
                        terms.add(text)
        self._specific = frozenset(terms)
        return self._specific


_GENERIC_TERMS = (
    "customer", "customers", "sales", "sale", "sold", "store", "stores", "item", "items", "date", "time", "year",
    "month", "number", "count", "total", "amount", "price", "cost", "name", "code", "type", "flag", "status",
    "unknown", "current", "first", "last", "quantity", "order", "orders", "value", "rate", "level", "with",
    "from", "description", "class", "list", "show", "data", "record", "records", "performance", "best", "numbers",
)

@dataclass(frozen=True)
class SqlCheck:
    name: str
    when: "re.Pattern"
    message: str
    require: Optional["re.Pattern"] = None
    forbid: Optional["re.Pattern"] = None

    def violated(self, question: str, sql: str) -> bool:
        if not self.when.search(question or ""):
            return False
        flat = " ".join((sql or "").split())
        if self.require is not None and not self.require.search(flat):
            return True
        return self.forbid is not None and bool(self.forbid.search(flat))


def _checks(raw) -> Tuple[SqlCheck, ...]:
    out = []
    for i, item in enumerate(raw or []):
        if not isinstance(item, dict) or not item.get("when") or not (item.get("require") or item.get("forbid")):
            raise ValueError(f"checks[{i}] needs 'when' and 'require' or 'forbid'")
        try:
            out.append(SqlCheck(
                name=str(item.get("name") or f"check_{i}"),
                when=re.compile(item["when"], re.I),
                require=re.compile(item["require"], re.I) if item.get("require") else None,
                forbid=re.compile(item["forbid"], re.I) if item.get("forbid") else None,
                message=str(item.get("message") or "The query does not follow a dataset rule.")))
        except re.error as e:
            raise ValueError(f"checks[{i}] has an invalid pattern: {e}") from e
    return tuple(out)


_lock = threading.Lock()
_cached: Optional[SemanticLayer] = None
_cached_key: Optional[Tuple[str, float]] = None


def _path() -> Path:
    configured = getattr(get_settings(), "SEMANTIC_LAYER_PATH", "") or ""
    if not configured:
        return DEFAULT_PATH
    path = Path(configured)
    if not path.is_absolute() and not path.exists():
        # Relative paths work from the repository root or from backend/.
        for base in (Path(__file__).resolve().parents[2], Path(__file__).resolve().parents[1]):
            if (base / path).exists():
                return base / path
    return path


def _tuple(value) -> Tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


def parse(raw: dict, digest: str = "") -> SemanticLayer:
    if not isinstance(raw, dict):
        raise SemanticLayerError("semantic layer must be a mapping")
    domain_raw = raw.get("domain") or {}
    time_raw = raw.get("time") or {}
    default = time_raw.get("default") or {}
    tables: Dict[str, TableSpec] = {}
    for name, body in (raw.get("tables") or {}).items():
        body = body or {}
        columns = body.get("columns") or {}
        if isinstance(columns, list):
            columns = {str(c): "" for c in columns}
        enums = {str(k): [str(x) for x in (v or [])] for k, v in (body.get("enums") or {}).items()}
        for col in enums:
            if col not in columns:
                raise SemanticLayerError(f"tables.{name}.enums.{col} is not a listed column")
        value_synonyms: Dict[str, Dict[str, Tuple[str, ...]]] = {}
        for col, mapping in (body.get("value_synonyms") or {}).items():
            if col not in columns:
                raise SemanticLayerError(f"tables.{name}.value_synonyms.{col} is not a listed column")
            if not isinstance(mapping, dict):
                raise SemanticLayerError(f"tables.{name}.value_synonyms.{col} must map stored values to phrases")
            for stored in mapping:
                if col in enums and str(stored) not in enums[col]:
                    raise SemanticLayerError(
                        f"tables.{name}.value_synonyms.{col}: {stored!r} is not one of the column's enums")
            value_synonyms[str(col)] = {str(stored): tuple(str(p).lower() for p in _tuple(phrases))
                                        for stored, phrases in mapping.items()}
        unlinked = frozenset(_tuple(body.get("unlinked")))
        if unlinked - set(columns):
            raise SemanticLayerError(f"tables.{name}.unlinked: {sorted(unlinked - set(columns))} are not listed columns")
        tables[str(name)] = TableSpec(str(name), str(body.get("description") or ""),
                                      {str(k): str(v or "") for k, v in columns.items()},
                                      enums, _tuple(body.get("synonyms")), value_synonyms, unlinked)
    metrics: List[MetricSpec] = []
    seen = set()
    for item in raw.get("metrics") or []:
        name = str(item.get("name") or "")
        if not name or not item.get("expression"):
            raise SemanticLayerError(f"metric {name or '?'} needs a name and an expression")
        if name in seen:
            raise SemanticLayerError(f"duplicate metric {name}")
        seen.add(name)
        missing = [t for t in _tuple(item.get("tables")) if t not in tables]
        if missing:
            raise SemanticLayerError(f"metric {name} uses tables not in the layer: {missing}")
        metrics.append(MetricSpec(name, str(item.get("description") or ""), str(item["expression"]),
                                  _tuple(item.get("tables")), tuple(s.lower() for s in _tuple(item.get("synonyms"))),
                                  _tuple(item.get("supersedes")), str(item.get("unit") or "")))
    policy = str(raw.get("column_policy") or "catalog")
    if policy not in ("catalog", "all"):
        raise SemanticLayerError("column_policy must be 'catalog' or 'all'")
    as_of = str(time_raw.get("as_of") or "")
    if as_of:
        from datetime import date as _date
        try:
            as_of = _date.fromisoformat(as_of).isoformat()
        except ValueError as exc:
            raise SemanticLayerError(f"time.as_of must be a YYYY-MM-DD date, got {as_of!r}") from exc
    time = TimeSpec(str(time_raw.get("timezone") or "UTC"), str(default.get("table") or ""),
                    str(default.get("column") or ""), as_of, bool(time_raw.get("live", False)))
    if time.live and time.as_of:
        raise SemanticLayerError("time.live and time.as_of cannot both be set")
    join_names = {str(k): str(v) for k, v in (raw.get("join_names") or {}).items()}
    for alias, target in join_names.items():
        tname, _, column = target.partition(".")
        if tname not in tables or column not in tables[tname].columns:
            raise SemanticLayerError(f"join_names.{alias}: {target} is not a listed column")
    if time.default_table and time.default_table not in tables:
        raise SemanticLayerError(f"time.default.table {time.default_table} is not in the layer")
    if time.default_table and time.default_column not in tables[time.default_table].columns:
        raise SemanticLayerError(f"time.default.column {time.default_column} is not a listed column")
    from .timeutil import validate_timezone
    validate_timezone(time.timezone)
    return SemanticLayer(
        version=str(raw.get("version") or "unversioned"), digest=digest,
        domain=DomainSpec(str(domain_raw.get("name") or "Data Genie"),
                          str(domain_raw.get("subject") or "your business data"),
                          str(domain_raw.get("summary") or ""), _tuple(domain_raw.get("example_questions"))),
        time=time, column_policy=policy, tables=tables, metrics=metrics,
        legacy_rules=bool(raw.get("legacy_rules", False)),
        examples=[ExampleSpec(str(e.get("question") or ""), " ".join(str(e.get("sql") or "").split()),
                              tuple(str(t).lower() for t in _tuple(e.get("tags"))))
                  for e in (raw.get("examples") or []) if e.get("question") and e.get("sql")],
        guidance=_tuple(raw.get("guidance")),
        public_terms=tuple(t.lower() for t in _tuple(raw.get("public_terms"))), join_names=join_names,
        public_unless_personal=tuple(t.lower() for t in _tuple(raw.get("public_unless_personal"))),
        checks=_checks(raw.get("checks")),
        model=_model(raw.get("semantic_model"), tables),
    )


def _model(raw, tables: Dict[str, "TableSpec"]):
    from .semantic_model import ModelError, parse_model
    try:
        return parse_model(raw, {name: list(t.columns) for name, t in tables.items()})
    except ModelError as exc:
        raise SemanticLayerError(str(exc)) from exc


def examples_path(path: Optional[Path] = None) -> Path:
    """The verified-example bank next to a layer: semantic/tpcds.yaml -> semantic/tpcds.examples.yaml.

    Machine-managed (app/verified_bank.py appends approved question/SQL pairs);
    its examples are merged into the layer's and checked the same way.
    """
    configured = getattr(get_settings(), "VERIFIED_EXAMPLES_PATH", "") or ""
    if configured:
        return Path(configured)
    path = path or _path()
    return path.with_name(f"{path.stem}.examples.yaml")


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def load(path: Optional[Path] = None) -> SemanticLayer:
    path = path or _path()
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise SemanticLayerError(f"cannot read semantic layer {path}: {exc}") from exc
    raw = yaml.safe_load(data) or {}
    bank = examples_path(path)
    extra = b""
    if bank.exists():
        extra = bank.read_bytes()
        added = (yaml.safe_load(extra) or {}).get("examples") or []
        if not isinstance(added, list):
            raise SemanticLayerError(f"{bank}: examples must be a list")
        raw["examples"] = list(raw.get("examples") or []) + added
    layer = parse(raw, hashlib.sha256(data + extra).hexdigest()[:12])
    log.info("semantic layer %s (%s) loaded: %d tables, %d metrics", layer.version, layer.digest,
             len(layer.tables), len(layer.metrics))
    return layer


def get_layer() -> SemanticLayer:
    """Cached layer; reloaded when the file or its example bank changes."""
    global _cached, _cached_key
    path = _path()
    key = (str(path), _mtime(path), _mtime(examples_path(path)))
    with _lock:
        if _cached is None or key != _cached_key:
            try:
                _cached = load(path)
            except (SemanticLayerError, OSError, yaml.YAMLError) as exc:
                if _cached is None or _cached_key is None or _cached_key[0] != key[0]:
                    raise  # at the start there is nothing to fall back to
                # A bad edit must not take a running app down: keep the last good version until the file is fixed.
                log.error("semantic layer %s not reloaded, keeping the last good version: %s", path.name, exc)
            _cached_key = key
        return _cached


def reset_layer() -> None:
    global _cached, _cached_key
    with _lock:
        _cached, _cached_key = None, None


def validate_against(layer: SemanticLayer, reflected: Dict[str, List[str]]) -> List[str]:
    """Problems between the layer and the live schema (physical name -> columns).

    Metrics that reference a missing table are disabled; callers decide whether
    the remaining problems are fatal (``SEMANTIC_STRICT``).
    """
    problems: List[str] = []
    for name, spec in layer.tables.items():
        physical = layer.physical(name)
        if physical not in reflected:
            problems.append(f"table {physical} is in the semantic layer but not in the database")
            continue
        live = set(reflected[physical])
        for col in spec.columns:
            if col not in live:
                problems.append(f"column {physical}.{col} is in the semantic layer but not in the database")
    disabled = []
    for m in layer.metrics:
        if any(layer.physical(t) not in reflected for t in m.tables):
            disabled.append(m.name)
    layer.disabled_metrics = disabled
    if disabled:
        problems.append(f"metrics disabled (missing tables): {', '.join(disabled)}")
    return problems


def apply_to_snapshot(snap, strict: bool = False):
    """Restrict a reflected snapshot to what the semantic layer approves.

    Under ``column_policy: catalog`` unlisted tables and columns are removed, so
    retrieval, prompts, value linking and the SQL validator never see them (a
    query naming one is rejected as an unknown column). Join edges survive only
    when both key columns stay visible. The snapshot version folds in the layer
    digest, so editing the layer invalidates every cache.
    """
    from .schema_introspection import compute_schema_version
    layer = get_layer()
    reflected = {name: [c.name for c in info.columns] for name, info in snap.tables.items()}
    problems = validate_against(layer, reflected)
    for problem in problems:
        log.warning("semantic layer: %s", problem)
    fatal = [p for p in problems if not p.startswith("metrics disabled")]
    if strict and fatal:
        raise SemanticLayerError("; ".join(fatal))
    tables = {}
    for name, info in snap.tables.items():
        visible = set(layer.visible_columns(name, reflected[name]))
        if not visible:
            continue
        info.columns = [c for c in info.columns if c.name in visible]
        info.primary_keys = [c for c in info.primary_keys if c in visible]
        info.foreign_keys = [fk for fk in info.foreign_keys
                             if all(c in visible for c in (fk.get("constrained_columns") or fk.get("cols") or []))]
        tables[name] = info
    edges = [e for e in snap.join_edges
             if e[0] in tables and e[2] in tables
             and e[1] in tables[e[0]].column_names and e[3] in tables[e[2]].column_names]
    problems = _check_examples(layer, tables, edges)
    if strict and problems:
        raise SemanticLayerError("; ".join(problems))
    hidden = sorted(set(snap.tables) - set(tables))
    if hidden:
        log.info("semantic layer hides %d reflected tables: %s", len(hidden), ", ".join(hidden[:10]))
    snap.tables, snap.join_edges = tables, edges
    snap.version = compute_schema_version(tables, edges) + "-" + layer.digest
    return snap


def _check_examples(layer: SemanticLayer, tables, edges) -> List[str]:
    """Examples teach the generator; each must pass the same SQL policy as generated SQL."""
    from .config import get_settings
    from .guardrails.sql_policy import validate_sql
    known = {name: set(info.column_names) for name, info in tables.items()}
    problems, rejected = [], []
    for ex in layer.examples:
        result = validate_sql(ex.sql, known, get_settings().MAX_ROWS, join_edges=edges)
        if not result.ok:
            rejected.append(ex.question)
            problems.append(f"example {ex.question!r} fails the SQL policy ({result.code}): {result.error}")
    layer.rejected_examples = rejected
    for problem in problems:
        log.warning("semantic layer: %s", problem)
    return problems

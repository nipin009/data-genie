"""Business metrics (semantic layer).

Metric definitions come only from the deployment's semantic layer file
(``app/semantic_layer.py``); nothing is defined in code. Each metric maps a
friendly name and synonyms to one governed SQL expression, so the generator
never guesses a formula (e.g. revenue from order lines, not order headers).
"""
from dataclasses import dataclass
from typing import Dict, List


@dataclass(frozen=True)
class Metric:
    name: str
    description: str
    expression: str  # SQL fragment (aggregate)
    tables: List[str]  # physical names
    synonyms: List[str]
    supersedes: tuple = ()
    unit: str = ""


def _metrics() -> List[Metric]:
    from .semantic_layer import get_layer
    layer = get_layer()
    return [Metric(m.name, m.description, m.expression, [layer.physical(t) for t in m.tables],
                   list(m.synonyms), tuple(m.supersedes), m.unit)
            for m in layer.active_metrics()]


class _MetricIndex(dict):
    """name -> Metric, always reflecting the currently loaded layer."""

    def _current(self) -> Dict[str, Metric]:
        return {m.name: m for m in _metrics()}

    def get(self, key, default=None):  # type: ignore[override]
        return self._current().get(key, default)

    def __getitem__(self, key):
        return self._current()[key]

    def __contains__(self, key) -> bool:
        return key in self._current()

    def __iter__(self):
        return iter(self._current())

    def __len__(self) -> int:
        return len(self._current())


METRIC_INDEX: Dict[str, Metric] = _MetricIndex()


def find_metrics(question: str) -> List[Metric]:
    q = (question or "").lower()
    hits: List[Metric] = []
    for m in _metrics():
        if m.name.replace("_", " ") in q or any(syn in q for syn in m.synonyms):
            hits.append(m)
    # A more specific metric ("net revenue after returns") replaces the general
    # ones it supersedes, so the generator never sees contradictory formulas.
    superseded = {name for m in hits for name in m.supersedes}
    return [m for m in hits if m.name not in superseded]


def metrics_context(metrics: List[Metric], include_notes: bool = True) -> str:
    """Matched metric formulas, after the layer's dataset notes unless ``include_notes`` is false
    (the workflow puts the notes first instead, as a prompt prefix that does not change)."""
    from .semantic_layer import get_layer
    notes = get_layer().prompt_notes() if include_notes else ""
    if not metrics:
        text = "No predefined business metric matched; use schema columns directly."
    else:
        lines = ["BUSINESS METRICS (use these expressions verbatim when applicable):"]
        for m in metrics:
            lines.append(f"- {m.name}: {m.description} => {m.expression}  [tables: {', '.join(m.tables)}]")
        text = "\n".join(lines)
    return f"{notes}\n{text}" if notes else text

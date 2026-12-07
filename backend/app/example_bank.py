"""Question -> SQL examples from the semantic layer, retrieved by tag overlap.

Examples live in the deployment's semantic layer file, and each one is checked
against the SQL policy when the layer is applied to the schema snapshot; a
failing example is never shown to the generator.
"""
import re
from typing import List

from .semantic_layer import ExampleSpec

SqlExample = ExampleSpec


def _examples() -> List[ExampleSpec]:
    from .semantic_layer import get_layer
    return get_layer().active_examples()


def retrieve_examples(question: str, limit: int = 3) -> List[ExampleSpec]:
    tokens = set(re.findall(r"[a-z0-9]+", (question or "").lower()))
    scored = [(sum(tag in tokens for tag in e.tags), e) for e in _examples()]
    return [e for score, e in sorted(scored, key=lambda item: item[0], reverse=True) if score][:limit]


def examples_context(question: str) -> str:
    found = retrieve_examples(question)
    if not found:
        return ""
    return "QUESTION→SQL EXAMPLES (adapt only with retrieved tables/columns):\n" + "\n".join(
        f"- Q: {e.question}\n  SQL: {e.sql}" for e in found)

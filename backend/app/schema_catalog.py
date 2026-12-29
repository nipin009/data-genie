"""Business metadata for approved tables, read from the semantic layer.

Reflection stays authoritative for types and foreign keys; the semantic layer
(``app/semantic_layer.py``) supplies business descriptions, enum values and
synonyms. This module keeps the small API the rest of the agent uses.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(frozen=True)
class TableMetadata:
    description: str
    columns: Dict[str, str]
    enums: Dict[str, List[str]] = field(default_factory=dict)
    synonyms: tuple = ()


def logical_name(physical_name: str) -> str:
    from .semantic_layer import SemanticLayer
    return SemanticLayer.logical(physical_name)


def metadata_for(physical_name: str) -> Optional[TableMetadata]:
    from .semantic_layer import get_layer
    spec = get_layer().table(physical_name)
    if spec is None:
        from .user_tables import described
        created = described(physical_name)
        return TableMetadata(created.description or "Table created by a user.", {}) if created else None
    return TableMetadata(spec.description, dict(spec.columns), dict(spec.enums), tuple(spec.synonyms))

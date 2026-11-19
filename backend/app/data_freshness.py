"""Read-only freshness metadata for the approved analytics schema."""
import re
from typing import Any, Dict, List

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .schema_introspection import SchemaSnapshot

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _time_columns(table) -> List[str]:
    """Prefer typed dates/timestamps, then conventional temporal names."""
    typed = [c.name for c in table.columns
             if ("date" in c.type.lower() or "time" in c.type.lower())
             and _IDENTIFIER.fullmatch(c.name)]
    named = [c.name for c in table.columns
             if (c.name.endswith("_at") or c.name.endswith("_date"))
             and _IDENTIFIER.fullmatch(c.name)]
    return list(dict.fromkeys(typed + named))


def collect_freshness(snapshot: SchemaSnapshot, engine: Engine) -> List[Dict[str, Any]]:
    """Return latest observed business timestamp for each scoped table.

    Identifiers originate from reflected schema metadata and are checked again
    before interpolation.  Values are aggregate-only and no user input is used.
    """
    report: List[Dict[str, Any]] = []
    with engine.connect() as conn:
        for table_name, table in sorted(snapshot.tables.items()):
            if not _IDENTIFIER.fullmatch(table_name):
                continue
            candidates = _time_columns(table)
            if not candidates:
                report.append({"table": table_name, "status": "no_temporal_column"})
                continue
            column = candidates[0]
            try:
                value = conn.execute(text(
                    f'SELECT MAX("{column}") AS latest_value FROM "{table_name}"'
                )).scalar()
                report.append({
                    "table": table_name,
                    "column": column,
                    "latest_value": value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None),
                    "status": "ok" if value is not None else "empty",
                })
            except Exception as exc:
                report.append({"table": table_name, "column": column, "status": "unavailable", "detail": str(exc)[:160]})
    return report

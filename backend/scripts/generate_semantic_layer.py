"""Create or refresh a semantic layer YAML from a live database.

    python -m scripts.generate_semantic_layer --output semantic/my_company.yaml
    python -m scripts.generate_semantic_layer --update semantic/default.yaml

New tables and columns are added with empty descriptions so a reviewer can
describe or delete them; sensitive columns from the guardrail policy are never
written. Existing descriptions, synonyms, enums and metrics are preserved.
Columns that no longer exist in the database are reported, not silently kept.
"""
import argparse
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml

from app.config import get_settings
from app.db import get_engine
from app.guardrails.policy import get_policy
from app.schema_introspection import extract_schema


# Names that usually hold personal or secret data. Matching columns are left out
# and reported, so a reviewer must add them deliberately (default-deny).
PII_NAME = re.compile(r"email|phone|mobile|address|street|postal|zip|ssn|social_security|birth|dob|passport|"
                      r"national_id|tax_id|iban|card|account_number|password|token|secret|ip_address", re.I)


def reflect(prefix: str) -> Dict[str, List[str]]:
    snap = extract_schema(get_engine(), table_prefix=prefix)
    return {name: [c.name for c in info.columns] for name, info in snap.tables.items()
            if not prefix or name.startswith(prefix)}


def merge(existing: Dict[str, Any], live: Dict[str, List[str]], prefix: str) -> Dict[str, Any]:
    sensitive = set(get_policy().sensitive_columns)
    out = dict(existing or {})
    out.setdefault("version", "1")
    out.setdefault("domain", {"name": "Data Genie", "subject": "your business data", "summary": "",
                              "example_questions": []})
    out.setdefault("time", {"timezone": "UTC"})
    out.setdefault("column_policy", "catalog")
    tables = dict(out.get("tables") or {})
    for physical, columns in sorted(live.items()):
        logical = physical[len(prefix):] if prefix and physical.startswith(prefix) else physical
        body = dict(tables.get(logical) or {})
        body.setdefault("description", "")
        known = dict(body.get("columns") or {})
        stale = [c for c in known if c not in columns]
        for c in stale:
            print(f"warning: {physical}.{c} no longer exists; remove it from the layer", file=sys.stderr)
        for c in columns:
            if c not in sensitive and c not in known and PII_NAME.search(c):
                print(f"excluded {physical}.{c}: looks like personal data; add it by hand if approved",
                      file=sys.stderr)
        body["columns"] = {c: known.get(c, "") for c in columns
                           if c not in sensitive and (c in known or not PII_NAME.search(c))}
        for c in stale:
            body["columns"][c] = known[c]
        tables[logical] = body
    out["tables"] = tables
    out.setdefault("metrics", [])
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", help="write a new layer to this path")
    group.add_argument("--update", help="refresh an existing layer in place")
    args = parser.parse_args()
    prefix = get_settings().TABLE_PREFIX or ""
    target = Path(args.update or args.output)
    existing = yaml.safe_load(target.read_text()) if args.update else {}
    layer = merge(existing, reflect(prefix), prefix)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(layer, sort_keys=False, allow_unicode=True, width=110))
    print(f"wrote {target}: {len(layer['tables'])} tables, {len(layer['metrics'])} metrics")


if __name__ == "__main__":
    main()

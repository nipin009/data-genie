"""Load the shared guardrail policy (policy.yaml) once per process."""
import hashlib
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, List, Pattern

import yaml

DEFAULT_POLICY_FILE = Path(__file__).with_name("policy.yaml")


@dataclass(frozen=True)
class GuardrailPolicy:
    version: str
    sensitive_columns: FrozenSet[str]
    direct_identifier_columns: FrozenSet[str]
    person_level_columns: FrozenSet[str]
    allowed_functions: FrozenSet[str]
    forbidden_cast_types: FrozenSet[str]
    limits: Dict[str, int]
    pii_request_patterns: List[Pattern] = field(default_factory=list)
    prompt_injection_patterns: List[Pattern] = field(default_factory=list)

    def limit(self, name: str, default: int) -> int:
        return int(self.limits.get(name, default))


def _lower_set(values) -> FrozenSet[str]:
    return frozenset(str(v).lower() for v in (values or []))


@lru_cache(maxsize=4)
def _load(path: str) -> GuardrailPolicy:
    raw_text = Path(path).read_text(encoding="utf-8")
    raw = yaml.safe_load(raw_text) or {}
    # The content hash makes the version change whenever a rule changes, even
    # if someone forgets to bump the declared version number.
    digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()[:12]
    return GuardrailPolicy(
        version=f"{raw.get('version', 0)}-{digest}",
        sensitive_columns=_lower_set(raw.get("sensitive_columns")),
        direct_identifier_columns=_lower_set(raw.get("direct_identifier_columns")),
        person_level_columns=_lower_set(raw.get("person_level_columns")),
        allowed_functions=frozenset(str(v).upper() for v in raw.get("allowed_functions") or []),
        forbidden_cast_types=_lower_set(raw.get("forbidden_cast_types")),
        limits={k: int(v) for k, v in (raw.get("limits") or {}).items()},
        pii_request_patterns=[re.compile(p, re.I) for p in raw.get("pii_request_patterns") or []],
        prompt_injection_patterns=[re.compile(p, re.I) for p in raw.get("prompt_injection_patterns") or []],
    )


def get_policy() -> GuardrailPolicy:
    return _load(os.getenv("GUARDRAIL_POLICY_FILE") or str(DEFAULT_POLICY_FILE))


def reload_policy() -> GuardrailPolicy:
    _load.cache_clear()
    return get_policy()

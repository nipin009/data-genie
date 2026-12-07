"""SQL validation entry point (compatibility facade).

The rules live in ``app/guardrails/sql_policy.py`` and the shared policy in
``app/guardrails/policy.yaml``. This module keeps the original import path
used by the graph, benchmark and tests.
"""
from .guardrails.policy import get_policy
from .guardrails.sql_policy import COMPLEXITY_CODES, ValidationResult, validate_sql

# Backwards-compatible module constants, sourced from the shared policy.
SENSITIVE_COLUMNS = set(get_policy().sensitive_columns)
ALLOWED_FUNCTIONS = set(get_policy().allowed_functions)
ALLOWED_STATEMENT = "SELECT"

__all__ = ["validate_sql", "ValidationResult", "SENSITIVE_COLUMNS", "ALLOWED_FUNCTIONS",
           "ALLOWED_STATEMENT", "COMPLEXITY_CODES"]

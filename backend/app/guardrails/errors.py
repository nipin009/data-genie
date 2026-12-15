"""Stable guardrail reason codes and the user-facing text for each.

Internal details (raw database errors, rejected SQL) go to logs and the audit
record. Clients receive only a code and one of these messages.
"""
from typing import Optional

PUBLIC_MESSAGES = {
    # SQL policy
    "empty_sql": "No query could be generated for that request.",
    "parse_error": "The generated query was not valid SQL.",
    "multiple_statements": "Only a single read-only query is allowed.",
    "not_select": "Only read-only SELECT queries are allowed.",
    "write_not_allowed": "Data changes are not allowed in analytics chat.",
    "select_into": "Only read-only SELECT queries are allowed.",
    "locking_clause": "Row-locking queries are not allowed.",
    "recursive_cte": "Recursive queries are not allowed.",
    "lateral_not_allowed": "That query shape is not allowed.",
    "function_not_allowed": "The query used a database function that is not allowed.",
    "cast_not_allowed": "The query used a type cast that is not allowed.",
    "schema_not_allowed": "The query referenced data outside the approved analytics schema.",
    "unknown_table": "The query referenced a table that is not in the approved schema.",
    "unknown_column": "The query referenced a column that does not exist.",
    "wildcard_projection": "Queries must select approved columns explicitly.",
    "sensitive_column": "That request needs personal or payment data, which is restricted.",
    "join_not_fk": "The query joined tables on a relationship that does not exist.",
    "cartesian_product": "The query combined tables without a join condition.",
    "too_many_joins": "The query joins too many tables. Try narrowing the question.",
    "too_complex": "The query is nested too deeply. Try a simpler question.",
    "limit_invalid": "The query used an invalid row limit.",
    "offset_invalid": "The query used an invalid row offset.",
    "regenerate_failed": "The query could not be safely normalized.",
    # Semantic / execution
    "semantic_requirement": "The generated query did not cover every part of the request.",
    "semantic_fanout": "The generated query would have double-counted values across a join.",
    "cost_exceeded": "That query would be too expensive to run. Try adding a date range or filter.",
    "execution_error": "The database could not run the generated query.",
    "db_busy": "The database is busy. Please try again shortly.",
    "llm_busy": "The language model is busy. Please try again shortly.",
    "llm_quota_exhausted": ("The language model's daily request quota is used up. Please try again tomorrow, "
                            "or choose another model."),
    "llm_timeout": "The language model did not respond in time. Please try again.",
    "llm_unavailable": "The language model is temporarily unavailable. Please try again in a minute.",
    "deadline_exceeded": "That question took too long to answer. Try a narrower question.",
    "sensitive_output": "The result contained restricted personal or payment data and was withheld.",
    "cancelled": "The request was cancelled.",
}

DEFAULT_MESSAGE = "I couldn't build a safe query for that."


def public_message(code: Optional[str]) -> str:
    return PUBLIC_MESSAGES.get(code or "", DEFAULT_MESSAGE)


class GuardrailError(Exception):
    """An expected, policy-driven refusal with a stable code."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code

    @property
    def user_message(self) -> str:
        return public_message(self.code)

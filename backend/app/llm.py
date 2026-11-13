"""Local open-weight LLM client for planning, SQL generation, and repair.

The application speaks Ollama's local HTTP API directly instead of relying on
a hosted-model SDK. Prompts and schema context therefore stay on the company's
network and the runtime supports free models such as qwen2.5-coder.
"""
import json
import re
from functools import lru_cache
from typing import Any, List, Optional, Type, TypeVar
from urllib.error import URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel

from .config import get_settings
from .logging_config import log

ModelT = TypeVar("ModelT", bound=BaseModel)


def _ollama_url(path: str) -> str:
    return get_settings().LLM_BASE_URL.rstrip("/") + path


@lru_cache(maxsize=8)
def _ollama_available(base_url: str, model: str) -> bool:
    """Cheap, cached readiness check that also verifies the configured model."""
    try:
        with urlopen(base_url.rstrip("/") + "/api/tags", timeout=0.25) as response:
            payload = json.loads(response.read().decode("utf-8"))
        names = {str(item.get("name", "")) for item in payload.get("models", [])}
        return model in names
    except (OSError, URLError, ValueError, json.JSONDecodeError):
        return False


def has_llm_runtime() -> bool:
    settings = get_settings()
    return settings.LLM_PROVIDER == "ollama" and bool(settings.LLM_MODEL) and _ollama_available(
        settings.LLM_BASE_URL, settings.LLM_MODEL
    )


def clear_llm_runtime_cache() -> None:
    """Call after an Ollama model is added or removed in a long-running app."""
    _ollama_available.cache_clear()


def _interaction(prompt: str, response_schema: Optional[dict] = None,
                 model: Optional[str] = None) -> str:
    """Run one local Ollama chat request and return only the response text."""
    settings = get_settings()
    if settings.LLM_PROVIDER != "ollama":
        raise RuntimeError("No local LLM provider is enabled.")
    payload: dict[str, Any] = {
        "model": model or settings.LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"temperature": 0.1},
    }
    # Ollama accepts a JSON Schema here and constrains output to valid JSON.
    if response_schema:
        payload["format"] = response_schema
    request = Request(
        _ollama_url("/api/chat"),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=settings.LLM_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Local Ollama request failed: {exc}") from exc
    return str((data.get("message") or {}).get("content") or "").strip()


def generate_structured(prompt: str, schema: Type[ModelT]) -> ModelT:
    """Generate and validate typed output before it can affect SQL."""
    raw = _interaction(prompt, schema.model_json_schema())
    if not raw:
        raise RuntimeError("Local model returned no structured output")
    return schema.model_validate_json(raw)


def _clean_sql(text: str) -> str:
    if "```" in text:
        match = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
        if match:
            return match.group(1).strip()
    return text.strip()


def generate_sql_with_llm(question: str, schema_context: str, history: Optional[List[dict]] = None) -> str:
    """Generate SQL only from an already verified plan and schema context."""
    if not has_llm_runtime():
        if get_settings().ALLOW_DETERMINISTIC_FALLBACK:
            from .fallback_sql import build_fallback_sql
            return build_fallback_sql(question, schema_context)
        return ""
    settings = get_settings()
    dialect = "SQLite" if settings.DATABASE_URL.startswith("sqlite") else "PostgreSQL"
    history_text = "\n".join(f"{m.get('role')}: {m.get('content')}" for m in (history or [])[-6:])
    prompt = f"""Generate exactly one valid {dialect} SELECT statement and no explanation.

The QUERY REQUIREMENTS and LIVE VALUE RESOLUTION are mandatory. Preserve every
resolved table, column, value, and date bound exactly. Use only supplied schema
objects and joins, an explicit LIMIT of at most 500, and no writes or DDL.

Schema and verified plan:
{schema_context}

Recent conversation:
{history_text}

Question: {question}
SQL:"""
    try:
        return _clean_sql(_interaction(prompt))
    except Exception as exc:
        log.warning("local SQL generation failed: %s", exc)
        if settings.ALLOW_DETERMINISTIC_FALLBACK:
            from .fallback_sql import build_fallback_sql
            return build_fallback_sql(question, schema_context)
        return ""


def summarize_with_llm(question: str, columns: List[str], rows: List[dict]) -> str:
    if not has_llm_runtime() or not get_settings().LLM_SUMMARIZER:
        return _grounded(question, columns, rows)
    prompt = f"""Answer only from these SQL results. Do not invent values.
Question: {question}
Columns: {columns}
Rows: {rows[:10]}
Total rows: {len(rows)}"""
    try:
        return _interaction(prompt) or _grounded(question, columns, rows)
    except Exception as exc:
        log.warning("local answer generation failed: %s", exc)
        return _grounded(question, columns, rows)


def _grounded(question: str, columns: List[str], rows: List[dict]) -> str:
    from .answer import grounded_answer
    return grounded_answer(question, columns, rows)


def repair_sql_with_llm(question: str, bad_sql: str, error: str, schema_context: str,
                        model: Optional[str] = None) -> str:
    if not has_llm_runtime():
        return ""
    prompt = f"""Return only a corrected single read-only SELECT statement.
Preserve every mandatory requirement in the verified plan and use only the
supplied schema.

Schema and verified plan:
{schema_context}
Question: {question}
Invalid SQL: {bad_sql}
Error: {error}
Corrected SQL:"""
    try:
        return _clean_sql(_interaction(prompt, model=model))
    except Exception as exc:
        log.warning("local SQL repair failed: %s", exc)
        return ""

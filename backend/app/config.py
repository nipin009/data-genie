"""Environment-based configuration. No schema hardcoded; DB URL is configurable."""
import os
from pathlib import Path
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Resolve against this source file so `uvicorn` may be started from either
    # repository root or backend/ while consistently loading the root .env.
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Primary store: local Postgres database "local_db" (dg_-prefixed tables).
    # Host Postgres runs on the default socket; override via DATABASE_URL env.
    DATABASE_URL: str = "postgresql+psycopg2://nipinmishra@/local_db?host=/tmp"
    # Never permit an empty prefix: it would expose unrelated tables when the
    # app connects to a shared database.
    TABLE_PREFIX: str = Field(default="dg_", pattern=r"^[A-Za-z][A-Za-z0-9_]*_$")
    # Ollama runs open-weight models locally, with no hosted-model API key.
    # qwen2.5-coder is a good free starting point for SQL generation.
    LLM_PROVIDER: Literal["ollama", "none"] = "ollama"
    LLM_BASE_URL: str = "http://127.0.0.1:11434"
    LLM_MODEL: str = "qwen2.5-coder:7b"
    LLM_ESCALATION_MODEL: str = ""
    LLM_TIMEOUT_SECONDS: int = 30

    QUERY_TIMEOUT_MS: int = 15000
    LOCK_TIMEOUT_MS: int = 3000
    MAX_ROWS: int = 500
    MAX_REPAIR_RETRIES: int = 2
    # 0 disables the optional PostgreSQL EXPLAIN cost ceiling.
    MAX_QUERY_COST: float = 0
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 10
    LLM_SUMMARIZER: bool = False
    ALLOW_SQL_PREVIEW: bool = True
    # Writes are deliberately off by default. Enabling requires both this flag
    # and API-key authentication; mutations still require per-request approval.
    ENABLE_MUTATIONS: bool = False
    MUTATION_APPROVAL_TTL_SECONDS: int = 300
    # Test/demo compatibility only. Production generic Text-to-SQL must use a
    # configured local model; this flag is false unless explicitly enabled.
    ALLOW_DETERMINISTIC_FALLBACK: bool = False

    # Disabled for local development. In production set AUTH_ENABLED=true and
    # provide comma-separated `secret:role` pairs.
    API_KEYS: str = ""
    AUTH_ENABLED: bool = False

    APP_ENV: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    FRONTEND_ORIGIN: str = "http://localhost:3000"

    @field_validator("FRONTEND_ORIGIN")
    @classmethod
    def frontend_origin_is_single_origin(cls, value: str) -> str:
        value = value.rstrip("/")
        if not value.startswith(("http://", "https://")) or "," in value:
            raise ValueError("FRONTEND_ORIGIN must be one explicit http(s) origin.")
        return value

    @model_validator(mode="after")
    def production_requires_access_controls(self) -> "Settings":
        if self.APP_ENV != "production":
            return self
        if not self.AUTH_ENABLED or not self.API_KEYS:
            raise ValueError("production requires AUTH_ENABLED=true and non-empty API_KEYS.")
        if self.ALLOW_DETERMINISTIC_FALLBACK:
            raise ValueError("production must not enable ALLOW_DETERMINISTIC_FALLBACK.")
        if self.LLM_PROVIDER == "none" or not self.LLM_MODEL:
            raise ValueError("production requires a configured local LLM provider and model.")
        if "localhost" in self.FRONTEND_ORIGIN or "127.0.0.1" in self.FRONTEND_ORIGIN:
            raise ValueError("production FRONTEND_ORIGIN cannot be a localhost origin.")
        return self


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    # Honour explicit env even when .env absent; pydantic-settings already does this.
    # Allow DATABASE_URL override via plain env var name DATABASE_URL.
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        s.DATABASE_URL = env_url
    return s

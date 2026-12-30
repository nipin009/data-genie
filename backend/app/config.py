"""Environment-based configuration. No schema hardcoded; DB URL is configurable."""
import os
from pathlib import Path
from functools import lru_cache
from typing import Literal, Optional

from pydantic import Field, SecretStr, field_validator, model_validator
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
    TABLE_PREFIX: str = Field(default="dg_", pattern=r"^([A-Za-z][A-Za-z0-9_]*_)?$")  # "" = no prefix
    # Ollama runs open-weight models locally, with no hosted-model API key.
    # qwen2.5-coder is a good free starting point for SQL generation.
    # Default model provider: "ollama" (local, nothing leaves the network) or
    # "gemini" (Google Gemini API; the question, schema context and, with
    # AGENT_LOOP or LLM_SUMMARIZER, result rows are sent to Google).
    LLM_PROVIDER: Literal["ollama", "gemini", "none"] = "ollama"
    # Let each request pick a configured provider (the model switch in the UI).
    LLM_SWITCHABLE: bool = True
    GOOGLE_API_KEY: SecretStr = SecretStr("")
    GEMINI_MODEL: str = "gemini-3.1-flash-lite"
    # Takes over for a call the main model cannot answer (overloaded, hanging, quota used up). "" = none.
    GEMINI_FALLBACK_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta"
    # Optional; empty = the model's default. Gemini 3 models are tuned for
    # their default sampling, so temperature is only sent when set here.
    GEMINI_THINKING_LEVEL: str = ""
    GEMINI_TEMPERATURE: Optional[float] = None
    # On HTTP 429, wait Google's suggested delay once when it is at most this long.
    GEMINI_RATE_LIMIT_WAIT_SECONDS: float = 60.0
    # Client-side pacing for keys with a per-minute quota (free tier: 15). 0 = off.
    GEMINI_REQUESTS_PER_MINUTE: int = 0
    GEMINI_MAX_CONCURRENCY: int = 8
    LLM_BASE_URL: str = "http://127.0.0.1:11434"
    LLM_MODEL: str = "qwen2.5:7b"  # the model the benchmarks were run with
    LLM_ESCALATION_MODEL: str = ""
    LLM_TIMEOUT_SECONDS: int = 30

    # Ollama runtime tuning: keep the model loaded, size the context window,
    # cap output length, and bound concurrent generations.
    LLM_KEEP_ALIVE: str = "30m"
    LLM_NUM_CTX: int = 8192
    LLM_SQL_MAX_TOKENS: int = 512
    LLM_PLAN_MAX_TOKENS: int = 512
    LLM_MAX_CONCURRENCY: int = 2
    # Deterministic decoding: the same question and context give the same SQL
    # on every replica.
    LLM_TEMPERATURE: float = 0.0
    LLM_SEED: int = 42
    # Optional second route, tried when the primary times out, errors, or has an
    # open circuit breaker. Empty model = no fallback; empty URL = same host.
    LLM_FALLBACK_MODEL: str = ""
    LLM_FALLBACK_BASE_URL: str = ""
    # Circuit breaker per model route: after N consecutive failures the route is
    # skipped for the cooldown, so requests fail fast instead of each waiting
    # out a full timeout.
    LLM_BREAKER_FAILURES: int = 3
    LLM_BREAKER_COOLDOWN_SECONDS: int = 30
    # Overall budget for one question across all model calls (0 = off). Each
    # model call gets at most the time remaining.
    REQUEST_DEADLINE_SECONDS: int = 90
    # One structured call returns both intent and query plan (saves a round trip).
    # Off by default: on qwen2.5:7b the larger nested JSON output exceeded the
    # 30s LLM timeout in ~5/18 benchmark questions (2026-12-05 runs), while the
    # two-call path had no timeouts and higher accuracy. Re-evaluate per model.
    LLM_MERGED_INTENT_PLAN: bool = False
    # SQL candidates per question. With 2, SQL from the governed compiler is
    # cross-checked by one model-written query, and a model-written query by a
    # second, independently prompted one; both are run and their results
    # compared (app/consensus.py). Each extra candidate costs one model call.
    # Verified-example answers are never cross-checked. 1 turns this off.
    SQL_CANDIDATES: int = 2

    # The answering loop (app/agent.py): the model looks values up, tries queries, reads the rows and checks them
    # against the question before it answers. "auto" uses it with a hosted model (the full schema and several
    # turns do not fit a small local model's context), "on" always, "off" never.
    # With it, rows of trial queries on the dataset are sent to the model; rows of created tables never are.
    AGENT_LOOP: Literal["auto", "on", "off"] = "auto"
    AGENT_MAX_STEPS: int = 6
    AGENT_STEP_MAX_TOKENS: int = 2048
    # The whole schema goes into the prompt while it fits this many characters; beyond it, the tables that
    # keyword search finds.
    AGENT_SCHEMA_CHARS: int = 30000

    # Database roles. DATABASE_URL is the least-privileged *query* role used for
    # generated SQL. Memory/audit tables and admin mutations may use separate
    # roles; empty values fall back to DATABASE_URL for local development.
    APP_DATABASE_URL: str = ""
    MUTATION_DATABASE_URL: str = ""
    ANALYTICS_SCHEMA: str = Field(default="public", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")

    QUERY_TIMEOUT_MS: int = 15000
    LOCK_TIMEOUT_MS: int = 3000
    IDLE_IN_TRANSACTION_TIMEOUT_MS: int = 10000
    WORK_MEM: str = Field(default="64MB", pattern=r"^\d+(kB|MB|GB)$")
    MAX_ROWS: int = 500
    MAX_REPAIR_RETRIES: int = 2
    # PostgreSQL EXPLAIN guards, checked in the same read-only transaction as
    # execution. 0 disables a guard.
    MAX_QUERY_COST: float = 1_000_000
    MAX_PLAN_ROWS: float = 10_000_000
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 10
    DB_MAX_CONCURRENT_QUERIES: int = 8

    # Guardrails. "report" logs complexity-rule violations without blocking,
    # for evaluating a new rule; security rules are always enforced.
    GUARDRAIL_MODE: Literal["enforce", "report"] = "enforce"
    RATE_LIMIT_PER_MINUTE: int = 20
    HISTORY_MAX_TURNS: int = 4
    HISTORY_MAX_CHARS: int = 1500
    MAX_SCHEMA_CONTEXT_CHARS: int = 6000

    # Caches and refresh. TTLs are in seconds; a size of 0 disables a cache.
    SCHEMA_CACHE_TTL_SECONDS: int = 600
    SQL_CACHE_SIZE: int = 1000
    SQL_CACHE_TTL_SECONDS: int = 86400
    RESULT_CACHE_SIZE: int = 256
    # With row-level security the same SQL returns different rows per user: scope
    # cached results to the principal (deploy/postgres/rls_example.sql).
    RESULT_CACHE_PER_PRINCIPAL: bool = False
    RESULT_CACHE_TTL_SECONDS: int = 300
    VALUE_INDEX_WARM_ON_STARTUP: bool = True

    # Semantic layer: the per-deployment YAML holding approved tables/columns,
    # descriptions, synonyms and metric formulas. Empty = semantic/default.yaml.
    # SEMANTIC_STRICT fails readiness when the layer and the database disagree.
    SEMANTIC_LAYER_PATH: str = ""
    # Verified-example bank merged into the layer; default <layer>.examples.yaml next to it.
    VERIFIED_EXAMPLES_PATH: str = ""
    SEMANTIC_STRICT: bool = False
    # Business time zone for "last month"/"today" and the DB session. Empty =
    # the semantic layer's time.timezone (UTC if unset).
    BUSINESS_TIMEZONE: str = ""

    LLM_SUMMARIZER: bool = False
    ALLOW_SQL_PREVIEW: bool = True
    # Writes are deliberately off by default. Enabling requires both this flag
    # and API-key authentication; mutations still require per-request approval.
    ENABLE_MUTATIONS: bool = False
    # Tables people create on the Data page (app/user_tables.py). They live in
    # their own schema; the main dataset is never writable from there.
    # Unset = on outside production.
    USER_TABLES_ENABLED: Optional[bool] = None
    USER_TABLES_SCHEMA: str = Field(default="user_tables", pattern=r"^[a-z_][a-z0-9_]*$")
    # Re-sync a live dataset (scripts/load_nyc.py) when the last sync is older
    # than this many hours, while the app runs. 0 = never.
    DATA_REFRESH_HOURS: float = Field(default=0, ge=0)
    MUTATION_APPROVAL_TTL_SECONDS: int = 300
    # Test/demo compatibility only. Production generic Text-to-SQL must use a
    # configured local model; this flag is false unless explicitly enabled.
    ALLOW_DETERMINISTIC_FALLBACK: bool = False

    # Disabled for local development. In production set AUTH_ENABLED=true and
    # provide comma-separated `secret:role` pairs.
    API_KEYS: str = ""
    AUTH_ENABLED: bool = False
    # OIDC sign-in (any standards IdP). With OIDC_ISSUER set, Bearer JWTs from
    # that issuer are accepted; API_KEYS remain for service-to-service callers.
    OIDC_ISSUER: str = ""
    OIDC_AUDIENCE: str = ""          # usually the client id
    OIDC_JWKS_URL: str = ""          # empty = discovered from the issuer
    OIDC_ALGORITHMS: str = "RS256,ES256"
    OIDC_ROLES_CLAIM: str = "groups"  # dotted path for nested claims, e.g. realm_access.roles
    OIDC_ADMIN_GROUPS: str = ""
    OIDC_ANALYST_GROUPS: str = ""    # empty = every signed-in user is an analyst

    APP_ENV: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: str = "INFO"
    # Replace user questions and generated SQL in logs with length + hash.
    # Unset = on in production, off elsewhere.
    LOG_REDACT_TEXT: Optional[bool] = None
    # ---- operations ----
    # Kill switch: False answers data questions with a clear "temporarily
    # unavailable" message and never generates SQL. Admins can also flip it at
    # runtime (POST /api/admin/kill-switch), shared through Redis.
    SQL_GENERATION_ENABLED: bool = True
    # Load shedding: questions being answered at once per process; more get a
    # fast 503 + Retry-After instead of queueing for minutes.
    MAX_INFLIGHT_REQUESTS: int = 32
    # Reflection bound: refuse to scan more tables than this (0 = no bound).
    MAX_REFLECT_TABLES: int = 2000
    # "text" for development, "json" for log pipelines (request id + principal on every line).
    LOG_FORMAT: Literal["text", "json"] = "text"
    METRICS_ENABLED: bool = True
    # Optional bearer token for GET /metrics (keep the API unpublished either way).
    METRICS_TOKEN: str = ""
    # Per-role EXPLAIN cost ceilings, e.g. "analyst:500000,admin:5000000";
    # roles not listed use MAX_QUERY_COST.
    MAX_QUERY_COST_BY_ROLE: str = ""
    # Wait for the configured model at startup and exit if it never appears.
    # Unset = on in production.
    STARTUP_REQUIRE_MODEL: Optional[bool] = None
    STARTUP_MODEL_WAIT_SECONDS: int = 120
    # Shared state across workers/replicas: rate limits, caches, the model
    # concurrency budget, the kill switch. Empty = per process (one dev process).
    REDIS_URL: str = ""
    # Apply pending migrations of Data Genie's own tables on first use.
    # Unset = on outside production; production runs scripts/migrate.py instead.
    AUTO_MIGRATE: Optional[bool] = None
    # Retention for chat history and request logs, enforced by
    # scripts/purge_old_records.py (0 = keep forever).
    DATA_RETENTION_DAYS: int = 90
    FRONTEND_ORIGIN: str = "http://localhost:3000"

    @field_validator("BUSINESS_TIMEZONE")
    @classmethod
    def business_timezone_is_known(cls, value: str) -> str:
        if value:
            from .timeutil import validate_timezone
            validate_timezone(value)
        return value

    @field_validator("FRONTEND_ORIGIN")
    @classmethod
    def frontend_origin_is_single_origin(cls, value: str) -> str:
        value = value.rstrip("/")
        if not value.startswith(("http://", "https://")) or "," in value:
            raise ValueError("FRONTEND_ORIGIN must be one explicit http(s) origin.")
        return value

    @field_validator("GEMINI_MODEL", mode="before")
    @classmethod
    def default_gemini_model(cls, v):
        return (v or "").strip() or "gemini-3.1-flash-lite"

    @field_validator("GEMINI_THINKING_LEVEL", mode="before")
    @classmethod
    def thinking_level(cls, v):
        v = (v or "").strip().lower()
        if v and v not in ("minimal", "low", "medium", "high"):
            raise ValueError("GEMINI_THINKING_LEVEL must be minimal, low, medium or high")
        return v

    @model_validator(mode="after")
    def production_requires_access_controls(self) -> "Settings":
        if self.APP_ENV != "production":
            return self
        if not self.AUTH_ENABLED or not (self.OIDC_ISSUER or self.API_KEYS):
            raise ValueError("production requires AUTH_ENABLED=true and OIDC_ISSUER (or API_KEYS).")
        if self.OIDC_ISSUER and not self.OIDC_AUDIENCE:
            raise ValueError("production OIDC requires OIDC_AUDIENCE.")
        if self.ALLOW_DETERMINISTIC_FALLBACK:
            raise ValueError("production must not enable ALLOW_DETERMINISTIC_FALLBACK.")
        if self.LLM_PROVIDER == "none" or not self.LLM_MODEL:
            raise ValueError("production requires a configured LLM provider and model.")
        if self.LLM_PROVIDER == "gemini" and not self.GOOGLE_API_KEY.get_secret_value():
            raise ValueError("LLM_PROVIDER=gemini requires GOOGLE_API_KEY.")
        if not self.SEMANTIC_STRICT:
            raise ValueError("production requires SEMANTIC_STRICT=true.")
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

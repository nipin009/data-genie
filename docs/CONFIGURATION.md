# Configuration

Set these as environment variables or in `.env` (start from [`.env.example`](../.env.example)).

The browser only talks to the web app's own `/api/*` route, a server-side proxy to `DATA_GENIE_API_URL`
(default `http://127.0.0.1:8001`). The API address and any service key are read on the server at request time and never
appear in the bundle.

The deterministic fallback is limited to supported demo templates; it declines unsupported requests rather than
substituting a plausible query. Keep it disabled in production.

| Var | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg2://USER@/local_db?host=/tmp` | Code default is the demo DB; set it to the `nyc` database for the app (`postgresql+psycopg2://USER@/nyc?host=/tmp`). TCP form `postgresql+psycopg2://USER:PASS@localhost:5432/nyc` also works |
| `TABLE_PREFIX` | `dg_` | Physical table prefix; empty for NYC and TPC-DS |
| `DATA_REFRESH_HOURS` | `0` | Sync the live NYC dataset when the last sync is older than this; 0 = off |
| `USER_TABLES_ENABLED` / `USER_TABLES_SCHEMA` | on outside production / `user_tables` | Tables people create on the Data page |
| `LLM_PROVIDER` / `LLM_BASE_URL` | `ollama` / `http://127.0.0.1:11434` | Local free-model runtime |
| `LLM_MODEL` | `qwen2.5:7b` | Installed Ollama model used for planning and SQL |
| `LLM_SWITCHABLE` / `GOOGLE_API_KEY` / `GEMINI_MODEL` | true / — / `gemini-3.1-flash-lite` | Model picker in the UI: local Ollama or Gemini per question (`model` in `/api/chat`, options from `/api/models`). Gemini is offered once a key is set; with Gemini the question and schema context are sent to Google |
| `LLM_ESCALATION_MODEL` | — | Optional one-time local repair model after a validation/execution failure |
| `QUERY_TIMEOUT_MS` / `MAX_ROWS` / `MAX_REPAIR_RETRIES` | 15000 / 500 / 2 | Guardrails |
| `MAX_QUERY_COST` / `MAX_PLAN_ROWS` | 1000000 / 10000000 | Postgres EXPLAIN guards, checked in the same read-only transaction as execution (0 disables) |
| `LLM_SUMMARIZER` | false | Optional LLM prose answer; rejected (grounded fallback) if it cites numbers not in the rows |
| `APP_DATABASE_URL` / `MUTATION_DATABASE_URL` | = `DATABASE_URL` | Separate roles for chat memory/audit and admin mutations |
| `ANALYTICS_SCHEMA` / `WORK_MEM` / `IDLE_IN_TRANSACTION_TIMEOUT_MS` | public / 64MB / 10000 | Pinned `search_path` and per-query session limits |
| `GUARDRAIL_MODE` | enforce | `report` logs complexity-rule hits (cartesian joins, join count, nesting, person-level caps) without blocking; security rules always enforce |
| `RATE_LIMIT_PER_MINUTE` / `LLM_MAX_CONCURRENCY` / `DB_MAX_CONCURRENT_QUERIES` | 20 / 2 / 8 | Per-principal rate limit and global concurrency bounds |
| `LLM_MERGED_INTENT_PLAN` | false | One structured LLM call returns intent and query plan (timed out on qwen2.5:7b; benchmark before enabling) |
| `AGENT_LOOP` | auto | The answering loop: `auto` with a hosted model, `on` always, `off` never. Sends rows of tried queries to the model |
| `AGENT_MAX_STEPS` / `AGENT_STEP_MAX_TOKENS` / `AGENT_SCHEMA_CHARS` | 6 / 2048 / 30000 | Steps per question, output size of a step, and the schema size up to which all tables are sent |
| `SQL_CANDIDATES` | 2 | SQL candidates per question, run side by side and compared; each extra one costs a model call (1 turns it off) |
| `VERIFIED_EXAMPLES_PATH` | `<layer>.examples.yaml` | Verified-example bank merged into the semantic layer |
| `LLM_KEEP_ALIVE` / `LLM_NUM_CTX` / `LLM_SQL_MAX_TOKENS` | 30m / 8192 / 512 | Ollama efficiency settings |
| `SQL_CACHE_SIZE` / `RESULT_CACHE_TTL_SECONDS` / `SCHEMA_CACHE_TTL_SECONDS` | 1000 / 300 / 600 | Validated-SQL cache, result cache and schema refresh (0 disables) |
| `MAX_SCHEMA_CONTEXT_CHARS` / `HISTORY_MAX_TURNS` | 6000 / 4 | Prompt size budgets |
| `SEMANTIC_LAYER_PATH` / `SEMANTIC_STRICT` | `backend/semantic/default.yaml` / false | Per-deployment semantic layer (approved tables/columns, synonyms, metrics, examples); strict fails readiness on a layer/database mismatch (required in production). Use `backend/semantic/tpcds.yaml` for TPC-DS; the layer's name also picks the golden/red-team files |
| `GEMINI_FALLBACK_MODEL` | `gemini-3.5-flash-lite` | Takes over when the main Gemini model is overloaded or out of quota (each model has its own). Empty = off; benchmarks switch it off so a score belongs to one model |
| `GEMINI_REQUESTS_PER_MINUTE` / `GEMINI_RATE_LIMIT_WAIT_SECONDS` | 0 (off) / 60 | Queue Gemini calls under a per-minute quota (free tier: set 14) instead of hitting HTTP 429; on a 429, wait Google's suggested delay once if it is at most this |
| `BUSINESS_TIMEZONE` | layer `time.timezone` (UTC) | Zone for "last month"/"today", also set on each query session |
| `LLM_TEMPERATURE` / `LLM_SEED` | 0 / 42 | Deterministic decoding |
| `LLM_FALLBACK_MODEL` / `LLM_FALLBACK_BASE_URL` | — | Second model route tried when the primary fails or its breaker is open |
| `LLM_BREAKER_FAILURES` / `LLM_BREAKER_COOLDOWN_SECONDS` | 3 / 30 | Per-route circuit breaker |
| `REQUEST_DEADLINE_SECONDS` | 90 | Overall time budget per question across model calls (0 = off) |
| `LOG_REDACT_TEXT` / `DATA_RETENTION_DAYS` | on in production / 90 | Questions and SQL logged as length+hash; `python -m scripts.purge_old_records` enforces retention |
| `AUTH_ENABLED` / `API_KEYS` | false / — | Optional API-key RBAC; keys use `secret:analyst` or `secret:admin` |
| `OIDC_ISSUER` / `OIDC_AUDIENCE` / `OIDC_ROLES_CLAIM` / `OIDC_ADMIN_GROUPS` / `OIDC_ANALYST_GROUPS` | — / — / groups / — / — | Sign-in with your identity provider: Bearer JWTs are validated against the issuer's keys; the principal is the user, roles come from the groups claim (required in production, with `AUTH_ENABLED`) |
| `REDIS_URL` | — | Shares rate limits, caches, the model concurrency budget, the kill switch and metrics across workers and replicas; falls back to per-process state if Redis is unreachable |
| `MAX_INFLIGHT_REQUESTS` | 32 | Questions answered at once per process; more get a fast 503 + Retry-After |
| `SQL_GENERATION_ENABLED` | true | Kill switch default; admins can override it at runtime (`/api/admin/kill-switch`) |
| `MAX_QUERY_COST_BY_ROLE` | — | Per-role EXPLAIN cost ceilings, e.g. `analyst:500000,admin:5000000` |
| `LOG_FORMAT` / `METRICS_ENABLED` / `METRICS_TOKEN` | text / true / — | `json` logs carry request id and principal; Prometheus metrics at `/metrics` |
| `AUTO_MIGRATE` | on outside production | Apply migrations on first use; production runs `python -m scripts.migrate` |
| `STARTUP_REQUIRE_MODEL` / `MAX_REFLECT_TABLES` | on in production / 2000 | Refuse to start without the model; bound schema reflection (only semantic-layer tables are reflected) |
| `FRONTEND_ORIGIN` | http://localhost:3000 | CORS |

For production, set `AUTH_ENABLED=true` and issue separate long random keys for
the `analyst` (chat) and `admin` (dashboard) roles. Send each key in
`X-API-Key`. The browser key setting is only suitable for an internal demo;
put public-facing authentication at a server-side gateway or SSO proxy.

Mutations are disabled by default. To use the human-reviewed admin mutation
workflow, set both `AUTH_ENABLED=true` and `ENABLE_MUTATIONS=true`, configure
an `admin` API key, inspect the preview response, then send its `proposal_id`
to the confirm endpoint with `confirmation` exactly equal to `APPLY`.

Set `APP_ENV=production` for a deployment. Startup then rejects missing API
authentication, a localhost browser origin, deterministic fallback, or an
unconfigured local model instead of quietly starting in an insecure mode.

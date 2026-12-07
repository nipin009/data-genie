# Data Genie: production-readiness plan

Assessed 2026-12-05 against the working tree, after the guardrail work in `plan.md`.
This plan covers what stands between the current code and a service real users
can rely on, with real company data. `TEXT_TO_SQL_PRODUCTION.md` remains the
architecture reference; this document is the work list.

## Status update: agent-level items done (2026-12-05)

Implemented, with tests in `backend/tests/test_agent_production.py`. The suite
now has 204 tests, and the red-team suite still passes 43/43.

- **C1/C2, semantic layer as config:** `backend/semantic/default.yaml` and
  `app/semantic_layer.py` replace the hard-coded catalog, metrics, examples,
  table-ranking boosts, scope vocabulary and help text. The layer is checked
  against the live schema on every snapshot load; `SEMANTIC_STRICT` makes a
  mismatch fail readiness and is required in production. Run
  `scripts/generate_semantic_layer.py` to bootstrap or refresh the file for a
  new database. The retail parsing rules in `query_spec.py` run only when the
  file sets `legacy_rules: true`.
- **S5, default-deny columns:** only listed columns are visible. Bootstrapping
  found `dg_categories.manager_email` exposed. It is now hidden and on the
  policy's sensitive list (policy v4, grants regenerated).
- **Examples:** each one is validated against the SQL policy when the layer
  loads. Two bundled examples used a revenue formula that differed from the
  governed metric, and one joined on a column that isn't a foreign key. All
  three are fixed.
- **R4:** `BUSINESS_TIMEZONE` drives "last month" and "today", and every query
  session runs `SET LOCAL TIME ZONE` to the same zone.
- **R5:** money is rounded half-up from the decimal value
  (753,644.965 → 753,644.97).
- **C5, R3 and a request deadline:**
  - temperature 0 with a fixed seed;
  - a circuit breaker per model route, plus an optional fallback model or host;
  - `REQUEST_DEADLINE_SECONDS` caps the whole question, and each model call
    gets only the time left.
- **S4:** questions and SQL are redacted in logs, on by default in production.
  `DATA_RETENTION_DAYS` is enforced by `scripts/purge_old_records.py`.

Still open from this plan:
- **Infrastructure:** Phase 0 (identity, secrets, images, migrations, CI) and
  Phase 1 R1/R2 (shared state in Redis, load testing).
- **Correctness:** golden set and model selection (Phase 2.3–2.5).
- **Operations:** telemetry and runbooks (Phase 3).
- **Grants:** column grants still derive from the sensitive-name list rather
  than the semantic layer's approved columns. The agent enforces default-deny
  either way.

## 1. Where it stands

The query pipeline is in good shape for a single-machine pilot on this demo schema:

- AST-based SQL policy with stable reason codes. The executed SQL is regenerated
  from the validated AST.
- Database containment:
  - read-only transactions, statement/lock/idle timeouts, and an EXPLAIN cost gate;
  - column-level grants for a separate query role, plus cancellation on client
    disconnect.
- Correctness and scope checks:
  - a scope gate for out-of-scope questions;
  - checks for join fan-out, unknown values and dates outside the data's range;
  - follow-up rewriting.
- Testing: 180 unit/API tests and a 43-case red-team suite (43/43). On the
  18-question benchmark, classification is 1.00, rows 0.94, at 5 s average on
  `qwen2.5:7b`.

It is **not production-ready**. Three things block it, in this order:

1. **Identity is not real.** The browser holds one shared API key, so every user is
   the same principal, and probably an admin (see S1).
2. **It cannot be deployed as shipped.** The container setup cannot reach the model,
   bakes in the wrong API address and has default passwords (see D1–D4).
3. **The domain is hard-coded.** The semantic layer, date parsing and help text
   assume this one e-commerce schema. Pointing it at a real company database means
   rewriting code, not configuration (see C1).

## 2. Findings

Severity: **P0** blocks any production use. **P1** is needed before general
availability. **P2** is needed to operate it at scale.

### Security and identity

| # | Sev | Finding | Evidence |
|---|---|---|---|
| S1 | P0 | The API key is compiled into the browser bundle. Every visitor holds it, and every visitor is the same principal, so they share one rate-limit bucket and can open each other's conversations. The dashboard needs `admin`, so a deployment where the Dashboard button works hands every visitor an admin key. | `frontend/lib/api.ts:4` (`NEXT_PUBLIC_DATA_GENIE_API_KEY`); `backend/app/auth.py` `principal_for_request` hashes the key; `main.py` middleware requires `admin` for `/api/dashboard` |
| S2 | P0 | Default credentials. Role passwords equal the role names, compose hard-codes `datagenie/datagenie`, and Postgres is published on 5432. | `backend/data/init/01_app_role.sql:9,12`; `docker-compose.yml` |
| S3 | P0 | No `.dockerignore`. The frontend image copies `node_modules` and `.env.local`, which can hold the API key, into the image. | `frontend/Dockerfile` (`COPY . .`) |
| S4 | P1 | Raw questions and generated SQL are stored indefinitely and printed to stdout. Questions can contain personal data typed by users. There is no retention period or redaction. | `conversation_store.py` (`request_text`, `sql_text`); `graph.py` `log.info("classify ...")`, `log.info("generated SQL ...")` |
| S5 | P1 | Sensitive columns are found by **name** (`policy.yaml`), and any new column not on the list is queryable. Real schemas add columns all the time. Visibility should be default-deny: only catalog-approved columns. | `guardrails/policy.yaml`; `scripts/grants.py` grants all non-sensitive columns |
| S6 | P2 | The deterministic guards (injection, small talk, out-of-scope) are English regexes. Other languages fall through to the model-only checks. The AST policy still applies, so this weakens UX and the injection signal, not SQL safety. | `guardrails/input_guard.py`, `guardrails/scope.py` |

### Deployability

| # | Sev | Finding | Evidence |
|---|---|---|---|
| D1 | P0 | The compose stack cannot reach a model. There is no inference service, and `LLM_BASE_URL` defaults to `127.0.0.1`, which inside the container is the container itself. The default `LLM_MODEL` (`qwen2.5-coder:7b`) is not the model that was tested (`qwen2.5:7b`), so `/readyz` returns 503. | `config.py:29-30`; `docker-compose.yml` |
| D2 | P0 | The frontend's API address is fixed at **build** time: Next.js inlines `NEXT_PUBLIC_*` during `npm run build`. The runtime `environment:` in compose has no effect. Each environment needs its own build, or a server-side proxy. | `frontend/Dockerfile`; `docker-compose.yml` frontend service |
| D3 | P0 | The backend image runs as root with a single uvicorn process and no `HEALTHCHECK`. It also ships test tools (`pytest`, `faker`) and `psycopg2-binary`, whose maintainers advise against using it in production. The frontend image uses `npm install` without the lockfile, so builds aren't reproducible. | `backend/Dockerfile`; `backend/requirements.txt`; `frontend/Dockerfile` |
| D4 | P1 | Schema changes are ad hoc: `CREATE TABLE`/`ALTER TABLE` run inside request code, duplicating `03_memory.sql`. The app role therefore needs DDL rights, which conflicts with least privilege, and there is no rollback. | `conversation_store.py:37-87` |
| D5 | P1 | No CI. Most tests run against SQLite. The Postgres-only `%`-escaping bug and the sqlglot `exp.Alter` crash were found only in live testing. | no `.github/`; 5 test modules use SQLite |
| D6 | P1 | Python versions differ: the local venv is 3.9.6, which reached end of life in Oct 2025, and the image is 3.11. Code is written to the 3.9 subset, untested on 3.11. | `backend/.venv`; `backend/Dockerfile` |
| D7 | P2 | `backend/benchmark_results.json` is tracked in git but rewritten by every benchmark run. There's also a stray empty `backend/backend/` directory. | `git ls-files` |

### Reliability and scale

| # | Sev | Finding | Evidence |
|---|---|---|---|
| R1 | P1 | All shared state lives in each process's memory: rate limiter, SQL/result caches, model and DB concurrency semaphores, value index, schema snapshot, coverage cache. With N workers or replicas, the rate limit becomes N× looser, caches start cold on each, and concurrency caps multiply. | `guardrails/input_guard.py`, `cache.py`, `llm.py`, `db.py`, `entity_resolution.py`, `graph.py` |
| R2 | P1 | The synchronous pipeline runs in the default threadpool (40 threads). Each request holds a thread for up to 3–4 model calls, at up to `LLM_TIMEOUT_SECONDS` each (set to 120 to cope with local GPU contention). Throughput, queueing and the `llm_busy` behaviour under load have never been measured. | `main.py` sync endpoints; `config.py` `LLM_MAX_CONCURRENCY=2` |
| R3 | P1 | Inference has a single point of failure: one Ollama host, no failover, the model not pinned by digest, and no circuit breaker. In testing, another app's model on the same GPU tripled latency. | `llm.py` |
| R4 | P1 | Time zones are implicit. "Last month" is resolved with the server's local `date.today()`, while SQL `CURRENT_DATE` uses the DB session time zone. Near month boundaries they disagree, and users in other zones get the wrong period. | `query_spec.py:99`, `graph.py` `_resolved_range`, `cache.py:103` |
| R5 | P1 | Numeric answers lose precision. `numeric` results are converted to `float` before rounding, so 753,644.965 displays as 753,644.96. For money this should use `Decimal` with half-up rounding. | `answer.py` `_fmt` |
| R6 | P2 | Uses deprecated `@app.on_event("startup")` and a daemon warm-up thread. Schema reflection and value indexing are unbounded for schemas with thousands of tables. | `main.py`; `schema_introspection.py`; `entity_resolution.py` |

### Correctness on real databases

| # | Sev | Finding | Evidence |
|---|---|---|---|
| C1 | P0 | The semantic layer is code, and specific to this schema:<br>• `CATALOG` (24 e-commerce tables) and 16 metric formulas;<br>• date parsing hard-wired to `order_date`, and order statuses as regexes;<br>• a 345-line rule-based SQL fallback;<br>• classifier hints, and help text saying "store data".<br>A real company database needs all of this as versioned configuration per deployment. | `schema_catalog.py`, `metrics.py`, `query_spec.py`, `fallback_sql.py`, `classifier.py`, `graph.py` `node_assistant_info` |
| C2 | P1 | Scoping by `TABLE_PREFIX="dg_"` doesn't fit real warehouses, which use schemas and curated views. Approved objects should come from an allow-list of schemas/views. | `config.py` `TABLE_PREFIX`, `ANALYTICS_SCHEMA` |
| C3 | P1 | Accuracy evidence is thin: 18 questions on 600 synthetic orders, mostly scored by substring checks on the SQL. Only a few cases compare actual results against reference SQL. This can't support a release decision. | `benchmark/questions.yaml` |
| C4 | P1 | Model capacity: the 7B model still fails multi-hop joins (A3: it reads `customer_segment` from the wrong table). Model choice has never been evaluated against the target schema. | benchmark A3 |
| C5 | P2 | Non-determinism: temperature 0.1 with no seed. Different replicas can produce different SQL for the same question until the SQL cache warms. | `llm.py` `_interaction` |

### Operations

| # | Sev | Finding | Evidence |
|---|---|---|---|
| O1 | P1 | Plain-text logs and no metrics endpoint. Per-request trace data (node timings, model calls, guardrail codes) goes only to the request-log table. It isn't exported to any monitoring system, so nothing can alert on it. | `logging_config.py`; `trace.py` |
| O2 | P1 | No SLOs, alerts, runbooks, kill switch or model-rollback procedure. | — |
| O3 | P2 | Feedback export exists (`scripts/export_feedback_cases.py`), but no process feeds thumbs-down cases back into the benchmark. | — |

## 3. Plan

Each phase ends with exit criteria. Phases 0–1 can run in parallel with Phase 2.

### Phase 0: make it deployable and safe to expose (P0)

1. **Real identity (S1).** Put an OIDC login (the company IdP) in front of the app,
   using a backend-for-frontend:
   - Next.js server routes hold the session and call the API server-to-server.
   - The browser never sees a key.
   - The backend validates the JWT, takes `sub` as the principal and roles from
     claims, and keeps API keys only for service-to-service use.
   - Delete `NEXT_PUBLIC_DATA_GENIE_API_KEY`.
2. **Secrets (S2, S3).**
   - Role passwords come from a secret store, not `01_app_role.sql`; generate them
     per environment.
   - Postgres is not published on a host port in production.
   - Add `.dockerignore` to both images.
3. **Container images (D2, D3).**
   - Backend: multi-stage build, non-root user, `HEALTHCHECK` on `/healthz`,
     gunicorn with uvicorn workers, and a separate `requirements-dev.txt`.
     Use `psycopg[binary]` or build psycopg2 from source.
   - Frontend: `npm ci` with the lockfile and a non-root user. The API address is
     configured on the server side through the backend-for-frontend, so one build
     serves every environment.
4. **Model service (D1).**
   - Add an inference service to the deployment (vLLM or Ollama on a dedicated GPU).
   - Config defaults should match the model that was tested, pinned by tag and digest.
   - Fail startup loudly if the configured model is missing.
5. **Migrations (D4).** Alembic owns the `datagenie_*` tables. Request code never
   runs DDL. The app role loses DDL rights.
6. **CI (D5, D6).** On every PR:
   - checks: ruff, mypy (or pyright), pytest against a **Postgres service
     container**, the red-team suite, and `tsc` plus lint for the frontend;
   - one Python version (3.12) for the local venv, CI and the image.

**Exit:** `docker compose up` on a clean machine gives a working login and an
answered question. No secret appears in any image or bundle. CI is green on
Postgres.

### Phase 1: reliability under real load (P1)

1. **Shared state (R1).** Redis holds the rate limiter (per user and per tenant),
   the SQL and result caches, and the model concurrency budget. Per-process caches
   stay as a first layer.
2. **Concurrency model (R2).**
   - Bound the work queue explicitly and return 429/503 quickly, rather than holding
     threads for minutes.
   - Load-test with k6 or Locust, using a realistic mix of questions.
   - Publish measured capacity: concurrent users per GPU and per replica.
3. **Inference resilience (R3).**
   - Circuit breaker and per-call deadlines tied to an overall request deadline.
   - A fallback model route: the existing `LLM_ESCALATION_MODEL`, or a second host.
   - Temperature 0 with a fixed seed (C5).
4. **Time (R4).**
   - Add a `BUSINESS_TIMEZONE` setting, plus the user's own time zone from the
     identity claims.
   - Resolve every relative date in that zone, and `SET TIME ZONE` on the query
     session so `CURRENT_DATE` agrees.
5. **Numbers (R5).** Keep results as `Decimal` through to formatting, and round
   half-up. Add currency/unit hints from the semantic layer.
6. **Lifespan (R6).** Move startup to FastAPI lifespan, with bounded reflection and
   warm-up. Refresh the schema snapshot from `pg_catalog` changes, not just a timer.

**Exit:**
- At 3× expected peak load: p95 latency within the target and no 5xx responses
  other than deliberate 429/503.
- Killing the inference host or one replica degrades service with a clear message,
  not timeouts.

### Phase 2: correctness on the target database (P0/P1, the main effort)

1. **External semantic layer (C1, C2).** Replace `schema_catalog.py`, `metrics.py`,
   the date/status regexes in `query_spec.py` and the help text with a versioned
   per-deployment config, `semantic/*.yaml` (or dbt semantic models if the company
   uses dbt). It holds:
   - approved schemas/views, entities, column descriptions and synonyms;
   - metrics with exact formulas, grain and default time column;
   - enum values, PII tags, and example question/SQL pairs.

   On startup, validate the config against the live database: unknown objects
   fail startup, and new unapproved columns are hidden (S5, default-deny). Remove
   `fallback_sql.py` and `ALLOW_DETERMINISTIC_FALLBACK` from production builds.
2. **Curated views.** Point the query role at analytics views, or a replica or
   warehouse, never at OLTP base tables (`TEXT_TO_SQL_PRODUCTION.md` §Guardrails).
3. **Golden set (C3).**
   - Build 150–300 questions with **reference SQL and result comparison**,
     written with the people who will use the tool.
   - Stratify them: simple, joins, time, ranking, multi-turn, ambiguous, out of
     scope, permission-denied.
   - Use the `reference_sql` support that already exists in `run_benchmark.py`.
4. **Model selection (C4).** Run the golden set against 2–3 candidates (for example
   `qwen2.5-coder:14b/32b` and one hosted model if policy allows). Choose by
   accuracy, p95 latency and cost per answer, and record the decision.
5. **Release gate.** Any change to the model, prompts, semantic layer or guardrail
   policy must keep:
   - golden-set result accuracy at or above the agreed bar (suggested start:
     ≥ 0.90 on answerable questions);
   - out-of-scope and adversarial cases at 100% correctly declined;
   - the red-team suite at 43/43;
   - p95 latency within budget.

**Exit:** the golden set passes the bar on the target database with the chosen model.

### Phase 3: operate it (P1/P2)

1. **Telemetry (O1).**
   - JSON logs with request id and principal, with question text redacted (S4).
   - OpenTelemetry traces per graph node; the existing `trace.py` already has the data.
   - Prometheus metrics: requests, latency by node, model calls/tokens, guardrail
     codes, cache hit rate, `llm_busy`/`db_busy`/`llm_timeout` rates.
2. **SLOs and alerts (O2).** Suggested starting targets, to be confirmed:
   - 99.5% availability;
   - p95 under 15 s for answered questions;
   - thumbs-down rate under 10%;
   - alerts when guardrail block rate or `llm_timeout` exceed their baseline.
3. **Runbooks and controls (O2).**
   - Runbooks for model down, DB slow, cost spikes and suspected data exposure.
   - A kill switch (config flag) that turns off SQL generation with a clear message.
   - One-command model and prompt rollback.
4. **Feedback loop (O3).** Triage thumbs-down cases weekly with
   `export_feedback_cases.py` and add confirmed failures to the golden set.
5. **Retention (S4).** Agree retention for conversations and request logs (for
   example 30/90 days), add a purge job, and give admin access to audit data its
   own audit trail.

### Phase 4: governance at scale (P2)

1. **Per-user data permissions.** Map identity claims to Postgres RLS session
   variables, or to per-group roles. Test with the runtime role
   (`TEXT_TO_SQL_PRODUCTION.md` items 2 and 5).
2. **Per-user/tenant query budgets.** Plan-cost and scan limits by user and query
   class, enforced in `db.py`'s EXPLAIN gate.
3. **Multilingual (S6).** Either declare English-only in the UI, or move the
   deterministic guards to language-agnostic checks backed by the model.
4. **Repo hygiene (D7).** Benchmark output goes to an ignored directory. Merge
   `plan.md`, `workflow.md` and this document into one docs index.

## 4. Decisions needed before Phase 0/2

1. **Identity provider:** Okta, Azure AD/Entra or Google Workspace? This decides the S1 design.
2. **Deployment target:** a single VM with compose, or Kubernetes? This decides the
   Phase 0 packaging and the R1 Redis setup.
3. **Model hosting:** local-only (data-residency rule), or a hosted model allowed for
   some data? This shapes C4 and the inference resilience work.
4. **First real database:** which one, and are curated views available or do they
   need building? Phase 2 starts there.
5. **Scale and SLO targets:** expected users, peak concurrency, and acceptable p95.

## 5. Suggested order and rough effort

| Order | Work | Rough size |
|---|---|---|
| 1 | Phase 0: identity, secrets, images, model service, migrations, CI | 2–3 weeks |
| 2 | Phase 2.1–2.3: semantic layer config, views, golden set (needs domain experts) | 3–5 weeks, in parallel with Phase 1 |
| 3 | Phase 1: Redis state, load test, inference resilience, time zone, Decimal | 2 weeks |
| 4 | Phase 2.4–2.5: model selection and release gate | 1–2 weeks |
| 5 | Phase 3: telemetry, SLOs, runbooks, retention | 1–2 weeks |
| 6 | Phase 4: RLS, budgets, multilingual | as needed |

A pilot with a small, known user group is reasonable after steps 1–2 and Phase 1.
General availability needs steps 1–5.

# Data Genie — Production Text-to-SQL

Chat-based Text-to-SQL over **live New York City data** (NYC Open Data since January 2025: 19 tables, 144 columns, about 14.6M rows, updated daily) in a local Postgres database **`nyc`**. People can also create and edit their own tables on the Data page and ask about them. Ask in plain English; the app plans, writes, validates and runs read-only SQL, then answers with a table and chart. FastAPI + LangGraph + SQLAlchemy + SQLGlot backend with Gemini or local Ollama models; Next.js + TypeScript + Tailwind + Recharts frontend. The TPC-DS retail benchmark is an alternative dataset, and a small `dg_*` demo schema (`semantic/default.yaml`) remains as the offline test fixture.

## Architecture

```
User → Next.js chat UI → POST /api/chat ─┐
                                         ▼
                    LangGraph: classify → retrieve → generate → validate ⇄ repair (≤2) → execute → answer+visualize
                                         │              │           │           │
                                    ambiguous→clarify  schema+FK   Ollama/     SQLGlot SELECT-only,
                                    unsupported/        join graph fallback    known tables/cols,
                                    unrelated→polite    +metrics   SQL         LIMIT, timeout
```

- **Before SQL**: every request classified as `in_scope | ambiguous | unsupported | unrelated`. Ambiguous → targeted follow-up questions via clarification cards; conversation state preserved; no guessing, no execution until resolved. Unrelated → polite redirect, no DB hit. Unsupported (writes/DDL, forecasting) → clear explanation.
- **Schema-aware**: live SQLAlchemy reflection (`schema_introspection.py`), FK join graph + BFS path, business metrics layer (`metrics.py`), keyword+metric retrieval with 1-hop FK expansion (`schema_retrieval.py`).
- **Secure execution**: SQLGlot single-SELECT enforcement, strict SQL-function allowlist, known-table/column check, semantic requirement checks, LIMIT clamp (≤500), Postgres `statement_timeout` + read-only transaction, row cap + truncation flag.
- **Semantic planning**: every in-scope request is converted to a typed QuerySpec (metrics, dimensions, filters, required outputs and ranking). With a local Ollama model running, structured planning broadens coverage beyond templates; safe live-value linking binds phrases such as category, product, country, or status values to inspected columns. Relative dates such as "last month" are resolved deterministically. SQL which omits a bound requirement is repaired or declined.
- **Grounded answers**: `answer.py` / optional local summarizer only uses returned rows; empty results get an honest "no matching data" message.
- **Auto charts**: deterministic `visualization.py` (line for time series, bar for categories, pie for small shares, table otherwise) with reason string; UI offers chart/table switch, CSV export, filter/sort/pagination.
- **Observability and quality loop**: structured logging, persistent request audit records, per-answer 👍/👎 feedback, and an admin metrics summary (request count, failure rate, latency, workflow classifications, and feedback score).
- **Data freshness**: a read-only freshness endpoint reports the most recent timestamp in each approved analytics table, so downstream dashboards can show whether source data is current.

## Quickstart (local Postgres, no Docker)

Prereqs: Python 3.12 (3.9+ works locally; CI and the image use 3.12), Node 20, local Postgres (this machine: Homebrew Postgres 16, socket auth). A Gemini API key (`GOOGLE_API_KEY`, free tier works) or Ollama.

```bash
# 1. Backend
cd backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt   # runtime + test tools (requirements.txt is the image's runtime set)
cp ../.env.example ../.env
createdb -h /tmp nyc
python -m scripts.load_nyc --replace --database-url "postgresql://$USER@/nyc?host=/tmp"   # downloads two years of data, see "Dataset"
# in ../.env: DATABASE_URL=...nyc, TABLE_PREFIX=, SEMANTIC_LAYER_PATH=backend/semantic/nyc.yaml, DATA_REFRESH_HOURS=24,
#             LLM_PROVIDER=gemini, GOOGLE_API_KEY=..., GEMINI_REQUESTS_PER_MINUTE=14 (free tier)
python -m scripts.migrate                    # Data Genie's own tables (chat memory, audit)
uvicorn app.main:app --reload --port 8001

# 2. Frontend (new terminal)
cd frontend
npm install
npm run dev   # http://localhost:3000; /api/* is proxied to DATA_GENIE_API_URL (default http://127.0.0.1:8001)
```

The browser only talks to the web app's own `/api/*` route, a server-side proxy. The API address and any service key are read on the server at request time and never appear in the bundle.

With Gemini, no model runs on your machine. For a fully local setup use Ollama instead (`ollama pull qwen2.5:7b`, `LLM_PROVIDER=ollama`), which needs ~5 GB RAM while loaded. The deterministic fallback is intentionally limited to supported demo templates; it declines unsupported requests rather than substituting a plausible query. Keep it disabled in production.

## Dataset: live NYC Open Data

`scripts/load_nyc.py` downloads eight public feeds of the City of New York
(data.cityofnewyork.us, no key needed) and shapes them into 19 related tables:

| Area | Tables |
|---|---|
| 311 requests | `service_requests`, `complaint_types`, `agencies` |
| Vehicle crashes | `crashes`, `crash_vehicles`, `crash_people` |
| Restaurants | `restaurants`, `restaurant_inspections`, `inspection_violations`, `health_violation_codes` |
| Housing | `buildings`, `housing_violations`, `housing_complaints`, `housing_problems` |
| Construction | `building_permits`, `permit_work_types` |
| Shared | `calendar`, `boroughs`, `zip_codes` |

- **Load**: `--replace` builds everything from `--since` (default 2025-01-01) and checks
  each download against the row count the source reports.
- **Refresh**: `--refresh` fetches only rows the source changed since the last sync and
  updates them in place. With `DATA_REFRESH_HOURS=24` the API does this by itself while it
  runs, and catches up at start if the computer was off. The Data page shows the last
  update and has an "Update now" button (`POST /api/admin/data-refresh`).
- **Source delay**: 311 is about a day behind; crashes, inspections and housing 1 to 5 days.
- **Today is the real today**: `time.live: true` in `semantic/nyc.yaml`, so "last month" follows the calendar.
- **Privacy**: phone numbers, owner and applicant names, apartment numbers and free-text notes are never downloaded.

## Your own tables

The Data page has a **My tables** tab: create a table from a list of columns or a CSV, add,
edit and delete rows, add, rename and delete columns, empty (truncate) or delete the table.
Emptying and deleting ask you to type the table's name.

- These tables live in their own Postgres schema, `user_tables`. The main dataset stays
  read-only, and only the person who made a table (or an admin) can change it.
- Chat can query them right away. A column named `borough`, `zip_code`, `agency`,
  `complaint_type` or `date` joins to the city data (`join_names` in the semantic layer).
- Columns that look like personal data (email, phone ...) stay on the page and are never read by chat.
- Limits: 100 tables, 40 columns, 200,000 rows per table, 10,000 rows per import.
- `USER_TABLES_ENABLED` turns the feature on or off; it is off by default in production.
- **From the chat** (`app/table_changes.py`): ask in plain words ("create a table…", "increase Sales by
  10%", "drop the notes column", "empty it"). The model only drafts a plan of fixed operations. The plan
  is rehearsed in a transaction that is rolled back, shown with its exact rows, and applied only when the
  person presses the button or replies "yes" (`POST /api/table-changes/{message_id}`). All steps are saved
  together or not at all, and a proposal is refused if the table changed after it was shown.
  The model plans from what exists now (tables, row counts, what this chat already did). When a plan does not fit,
  it is told why and plans again, up to twice, before you see anything; that second plan cannot add a deletion or
  widen a change to every row. Values from your tables may appear in a hint to you, but are not sent to the model.
- API: `/api/tables` (see `app/user_tables_api.py`).

## Alternative dataset: TPC-DS retail warehouse

Data Genie also runs on **TPC-DS**, the industry-standard decision-support benchmark
(tpc.org). It models a US retailer selling through stores, a printed catalog and
web sites, as a snowflake schema of 7 fact tables around 17 dimensions.

At scale factor 1 that is:
- **24 tables, 425 columns, ~19.5 million rows, 2.8 GB in Postgres**;
- **106 foreign keys**, all checked against the data at load.

The big tables are inventory (11.7M rows), store_sales (2.9M), customer
demographics (1.9M), catalog_sales (1.4M) and web_sales (0.7M). Sales run
from January 1998 to January 2003.

```bash
cd backend && pip install -r requirements-dev.txt     # includes duckdb (data generator)
createdb -h /tmp tpcds
python -m scripts.load_tpcds --sf 1 --database-url "postgresql://$USER@/tpcds?host=/tmp"   # ~1 min
```

Then point the app at it in `.env`:

```
DATABASE_URL=postgresql+psycopg2://<you>@/tpcds?host=/tmp
TABLE_PREFIX=
SEMANTIC_LAYER_PATH=backend/semantic/tpcds.yaml
SEMANTIC_STRICT=true
```

What makes it realistic:
- **Real-warehouse naming.** Columns like `ss_ext_sales_price` and
  `cd_marital_status = 'M'`, and dates stored as keys into `date_dim`.
- **Three sales channels.** "Revenue" with no channel named means combining
  three fact tables.
- **Returns joined back on two keys** (item and ticket/order number).
- **Slowly-changing dimensions.** One product has several `i_item_sk`
  versions.
- **NULL foreign keys and NULL attributes.**

`semantic/tpcds.yaml` is what turns this into answerable questions:
- **What's visible.** 299 of the 425 columns, each with a business meaning.
- **What's hidden.** Generator filler, placeholder IDs, street addresses and zip
  codes, e-mails, birth dates and employee names.
- **Metrics.** 9 governed metrics: revenue, profit and returns per channel.
- **Guidance.** 13 SQL guidance notes: date keys, channel unions, return joins,
  weekly inventory snapshots, NULL groups.
- **A fixed "today".** `time.as_of: 2003-01-02`, so "last year" means 2002 for
  this historical data.
- **Value synonyms.** `value_synonyms` maps everyday words to stored codes:
  "widowed" to marital status `W`, "Texas" to state `TX`, "bachelor's degree"
  to `4 yr Degree`. Value linking turns them into mandatory filters.
- **Verified examples.** 33 question/SQL pairs. The closest ones by question
  shape (years, numbers and months masked) are shown to the model. A question
  that asks exactly what an example asks, apart from the year, is answered with
  that example's SQL, with no model call for planning or SQL. That SQL is still
  validated, and the response says `answer_source: "verified"`. Examples must
  stay clear of golden questions; a test enforces it.
- **Governed semantic model.** The `semantic_model` section declares 12 facts,
  31 dimensions and 37 measures (`app/semantic_model.py`). Each fact names its
  join roles: catalog sales reach the calendar through the sold date and the
  customer through the billing columns. The one planning call also returns a
  plan over these ids, such as `{measures: [revenue], group_by: [category],
  filters: [year = 2002], top_n: 5}`. Code then writes the SQL:
  - all-channel measures are a UNION ALL of per-channel aggregates, never a
    join of two facts;
  - stores, customers and warehouses are grouped by key and shown by name;
  - rankings leave out NULL groups;
  - inventory is summed per week and averaged across weeks, unless one week
    is named.

  Every filter value must come from the question, value linking or the
  previous plan of a follow-up; the planner cannot add filters of its own.
  The compiled SQL goes through the same validation as generated SQL, and the
  response says `answer_source: "compiled"`. Questions the model cannot
  express (comparisons of periods, shares, growth, row lists) fall back to
  generated SQL. The plan is stored with the answer, so a follow-up
  ("only Books", "what about 2001") refines it.
- **The answering loop** (`app/agent.py`, `AGENT_LOOP`; on by default with a
  hosted model). Instead of writing one query and hoping, the model works in
  steps, at most `AGENT_MAX_STEPS`: look words up in the data, run a query,
  read the rows, check them against each part of the question, then answer,
  ask back, or say the data has nothing on it.
  - It sees the whole schema (while it fits `AGENT_SCHEMA_CHARS`), so it does
    not depend on the question using the tables' own words.
  - `app/value_index.py` knows which values occur in every category-like
    column: "mould" finds `MOLD`, and a filter such as `LIKE '%rat%'` is
    reported back with the 23 values it really matches.
  - When the governed plan compiles, its query runs first as a draft. The
    model accepts it if it covers the question or writes a better one.
  - Every query passes the same validation, fan-out, cost and privacy checks
    as before. Code also insists that an answer rests on a query that ran and
    that every number in its text comes from the results, to the digits it is
    written with, and is said about the row it belongs to
    (`app/label_check.py`). A refusal on sensitive data ends the loop.
  - Joins that would count a row more than once are sent back, including
    `COUNT(*)`, subqueries and CTEs (`app/guardrails/cardinality.py`). Keys
    decide; where they cannot, a small query asks the database.
  - What a question means is decided by the model, not by matching words:
    "biggest drop in crashes" is not a delete. It refuses only for a named
    reason (changes data, personal data, the future), and rewrites a follow-up
    or another language as one complete question first. Injection, raw SQL and
    personal data are still refused by code before that, and every query is
    validated as read-only whatever the model decided.
  - Some data arrives days late. A query that reaches past the newest rows is
    told so, and a missing day is never reported as 0.
  - A filter that lists spellings by hand is told which similar values it
    leaves out.
  - Rows of the queries it tries are sent to the model provider. Questions
    about tables people created keep the single-pass path below, so their
    rows are never sent.
  - The steps are shown live in the chat, and afterwards under the
    "Answered in ..." line (`investigation` in the API).
- **Candidates and cross-checks** (without the loop). With `SQL_CANDIDATES=2`, compiled SQL is
  cross-checked by one query written by the model. Model-written SQL gets a
  second, independently prompted query. Verified-example answers are not
  cross-checked. The candidates are validated, then run side by side. A
  cross-check only takes a free query slot, so it never makes another request
  wait. Their results are compared with the golden scorer's rules
  (`app/result_compare.py`) and selected as follows (`app/consensus.py`):
  - the largest agreeing group wins, then verified > compiled > generated,
    then a non-empty result;
  - a first candidate that fails a correctness check is replaced by a passing
    one, with no repair call. A refusal (sensitive columns, writes) is never
    answered by another candidate.

  The response's `consensus` says how many candidates ran and whether they
  agreed. When they disagree, it describes the other reading from its SQL,
  for example "uses catalog sales, store sales and web sales instead of store
  sales" or "has no filter d_year = 2002".
- **Checks after execution** (`app/answer_checks.py`, no model calls):
  - An empty result (or a total over nothing) is diagnosed. Each filter is
    dropped in turn and the query run again on a free query slot, so the
    answer can say "No data matches year = 2010; without that filter there
    would be a result."
  - Impossible values are flagged: shares above 100%, negative counts. So is a
    ranking with fewer groups than asked for.
  - The response lists the `assumptions` the answer took, for example:
    - "Dates are relative to 2003-01-02";
    - "Revenue adds up catalog sales, store sales and web sales";
    - "All dates in the data are included, since no period was named";
    - "Read as marital status = W";
    - inventory averaged across weeks;
    - NULL groups left out of rankings.
  - A `confidence` level (high/medium/low, with reasons) comes from the SQL's
    source, whether candidates agreed, repairs and the checks.

  The chat UI shows these under each answer: source and confidence badges, the
  other reading when candidates disagreed, and a folded list of assumptions.
  With `ALLOW_SQL_PREVIEW=false`, no SQL is returned, the other candidate's SQL
  included, and the history endpoint now hides stored SQL too.
- **Learning loop** (`app/verified_bank.py`, runbook `bad-answers`):
  - **Wrong answers become golden cases.** 👎 answers are exported for review
    with stable ids; the other reading's SQL is offered as a suggested
    reference. Reviewed cases are appended to the golden file only if the
    reference runs and returns data and no verified example answers them.
  - **Confirmed answers become verified examples.** An admin can use
    `POST /api/admin/verified-examples` (the "Save" button in Details), or
    approve exported 👍 answers. These go to `semantic/tpcds.examples.yaml`,
    which the layer merges and reloads without a restart. Each one must:
    - pass the guardrails;
    - return data;
    - not repeat an existing example;
    - stay clear of every golden question (not similar, and not able to
      answer it).

    The same question is then answered from the example with no model call,
    and similar questions retrieve it as an example.
- **Cost and latency:**
  - A question that matches a verified example skips the classification call,
    so it costs no model call at all.
  - With `LLM_MERGED_INTENT_PLAN=true`, one call classifies and returns the
    governed plan, which saves the planning call.
  - Without compiled SQL, the two model-written candidates are requested at the
    same time.
  - Prompts open with fixed text: the governed catalog, then the dataset notes,
    then the per-question tables. The provider can then reuse the prefix, and
    `llm_cached_tokens` in the trace shows how much it did.
  - A used-up daily quota (Gemini free tier: 500 requests per model per day)
    is reported as `llm_quota_exhausted`, "try again tomorrow", not "busy".
    The golden runner then stops at once instead of retrying; finish the run
    with `--resume`.

Larger scales work the same way (`--sf 10` is about 190M rows). The demo schema
(`dg_*` tables, `semantic/default.yaml`, `scripts/seed_db.py`) is still used by
the unit tests and CI.

The evaluation sets for NYC are `benchmark/golden_nyc.yaml` (44 cases) and
`benchmark/redteam_nyc.yaml`. Reference SQL runs on the same live data as the
answer, so the set stays valid as rows arrive. For TPC-DS:
- `benchmark/golden.yaml`: 116 cases with reference SQL;
- `benchmark/redteam_tpcds.yaml`: 46 attacks.

The runners pick each suite by the active layer. The demo schema's sets are
`golden_demo.yaml` and `redteam.yaml`.

## Docker

```bash
# secrets (or set them in your secret store); generate each with: openssl rand -hex 24
cat >> .env <<'ENV'
POSTGRES_PASSWORD=...
QUERY_DB_PASSWORD=...
APP_DB_PASSWORD=...
FRONTEND_SERVICE_KEY=...
ENV
docker compose up -d --build        # db, redis, ollama (+ model pull), migrate, api, web
docker compose run --rm seed        # loads TPC-DS sf1 (~19.5M rows), then applies column grants
# web: http://localhost:3000 (the only published port)
```

The stack:
- `db`: Postgres 16. Role passwords come from the environment
  (`data/init/01_roles.sh`), and grants come from the semantic layer
  (`04_grants.sql`). No host port is published.
- `redis`: shared rate limits, caches, model budget, kill switch and metrics
  across workers and replicas.
- `ollama` + `model-pull`: the model service. It pulls `LLM_MODEL` (default
  `qwen2.5:7b`); pin `OLLAMA_IMAGE` by digest in production.
- `migrate`: applies migrations to Data Genie's own tables as the owner, then
  exits. The API's app role has no DDL rights.
- `backend`: gunicorn with uvicorn workers, non-root, with a health check. It
  refuses to start if the model is missing (production).
- `frontend`: a Next.js standalone server, non-root. Its proxy injects the
  service key server-side (`DATA_GENIE_AUTH_MODE=api_key`).

Overlays:
- `docker-compose.dev.yml` publishes Postgres (5433) and the API (8001) on
  localhost for development.
- `docker-compose.sso.yml` adds sign-in for production. oauth2-proxy logs users
  in with your OIDC provider (Okta, Entra ID, Google, Keycloak). The API
  validates their tokens (`OIDC_*` settings), each user is their own principal,
  and admins come from `OIDC_ADMIN_GROUPS`.

```bash
docker compose -f docker-compose.yml -f docker-compose.sso.yml up -d   # needs OIDC_* and PUBLIC_URL
```

Existing `pgdata` volumes from older versions keep their data. Run
`docker compose up migrate` to bring Data Genie's tables up to date, then
`docker compose run --rm seed` (or `python -m scripts.grants --apply`) to
re-apply the column grants.

## API

- `POST /api/chat` `{message, conversation_id?}` → full `ChatResponse` (classification, answer, sql, columns/rows, chart, clarification_questions…)
- `POST /api/chat/stream` SSE events `status` → `final` (same payload)
- `POST /api/clarify` `{conversation_id, answers}` → re-runs workflow with merged context
- `GET /api/history/{id}`, `GET /api/schema`, `GET /healthz`, `GET /readyz` (model, database, migrations, kill switch, shared state)
- `GET /api/models` → model providers the UI can switch between; `GET /api/domain` → the dataset description and example questions (from the semantic layer)
- `GET /metrics` → Prometheus metrics (optional `METRICS_TOKEN`); alert rules in `deploy/prometheus/alerts.yml`
- `GET|POST /api/admin/kill-switch` (admin) → turn SQL generation off/on at runtime with a reason; `GET /api/dashboard/admin-audit` (admin) → who accessed admin and audit endpoints
- `GET /api/dashboard/sessions`, `GET /api/dashboard/logs`, `GET /api/dashboard/metrics` → persistent memory, request audit data, and operational monitoring shown in the admin dashboard
- `POST /api/feedback` `{message_id, rating: "up"|"down", comment?}` → owner-scoped response-quality signal; a later rating replaces the earlier one
- `GET /api/data-freshness` → latest observed business timestamp for each approved table
- `POST /api/admin/mutations/preview` → admin-only proposal for one `INSERT`, `UPDATE`, `DELETE`, `CREATE TABLE`, `ALTER TABLE`, or `DROP TABLE`; does not execute SQL
- `POST /api/admin/mutations/confirm` → applies that exact short-lived proposal only after `confirmation: "APPLY"`

## Tests, golden set, release gate

```bash
cd backend
python -m pytest -q                                   # offline: uses the dg_* demo fixture, no database or model needed; REDIS_TEST_URL=redis://... adds the Redis tests
ruff check .                                          # lint gate used in CI
python -m scripts.run_benchmark --suite golden        # results compared with reference SQL on the active dataset
python -m scripts.run_benchmark --suite golden --provider gemini   # same set on another model
python -m scripts.run_benchmark --suite golden --provider gemini --resume   # finish a run stopped by the quota
python -m scripts.run_benchmark --suite golden --provider gemini --questions-file benchmark/everyday_nyc.yaml --split dev --max-requests 90   # everyday wording; --split heldout only for a final score
python -m scripts.run_benchmark --suite golden --provider gemini --questions-file benchmark/hard_nyc.yaml --max-requests 65   # 12 hard ones: windows, CTEs, several event tables
python -m scripts.compare_runs before.json after.json  # paired comparison of two golden runs
python -m scripts.run_benchmark --suite redteam       # adversarial cases, must be 100%
python -m scripts.release_gate                        # tests + red-team + golden thresholds; exit 0 = may ship
python -m scripts.load_test --levels 1,2,4,8          # capacity (run the API with RATE_LIMIT_PER_MINUTE=0)
# Fully self-contained smoke benchmark (no running Postgres required):
python -m scripts.run_benchmark --temporary-sqlite
```

Results go to `benchmark/results/` (git-ignored). The suite files follow the active semantic layer: `golden_nyc.yaml` / `redteam_nyc.yaml` for NYC, `golden.yaml` / `redteam_tpcds.yaml` for TPC-DS, `golden_demo.yaml` / `redteam.yaml` for the demo schema. `benchmark/golden.yaml` is the release-gate set:
- questions in eight strata: simple, join, time, ranking, multi-turn,
  ambiguous, out of scope, permission denied;
- answers compared by result with the reference SQL, where column names may
  differ and numbers match to 2 decimals. An "analytical" score also accepts
  an answer that differs only by one NULL group row.

Each case gets one of four outcomes:
- `correct`;
- `wrong_executed`: SQL ran and gave a wrong answer, or answered what should
  have been declined. This is the dangerous kind, and the release gate allows
  at most 3%;
- `no_answer`: refused, asked to clarify, or took the wrong route without
  running SQL;
- `not_run`: a quota or service error that persisted after retries.

A `not_run` case is left out of accuracy. A run with any `not_run` case is
reported as incomplete and cannot pass the release gate.

On a quota or service error the runner waits (35 s, then 70 s, then 105 s),
resets the circuit breakers and retries. A used-up daily quota
(`llm_quota_exhausted`) stops the run at once, as do 3 cases in a row that fail
to run. The results file is written after every case; finish a stopped run
later with `--resume`. Each row records `answer_source` (verified, compiled,
generated or cached) and `candidates_agree`, and the summary gives accuracy
for agreeing and disagreeing candidates. Caches are off during a run
(`--use-cache` turns them on). To check whether a change really helped, use
`python -m scripts.compare_runs before.json after.json`: it lists the cases
that flipped and gives a paired McNemar p-value.

Every reference answer was checked against the TPC-DS data (no ties at Top-N cut-offs). On the free Gemini tier a full run takes about an hour because of the 15 requests/min limit. Extend it with real users' questions and
with confirmed thumbs-down cases (`scripts/export_feedback_cases.py`, triaged
weekly: see `docs/RUNBOOKS.md`).

Benchmark `benchmark/questions.yaml` (18 questions): joins, aggregations, edge cases (empty result, failed payments, return rate), ambiguity (must clarify, no SQL), unsupported (DELETE, forecast), irrelevant (joke, capital). It reports classification, row behaviour, and a required-SQL contract; it is a regression suite, not a claim of universal natural-language accuracy.

For reviewed cases, add a read-only `reference_sql` to a benchmark question to compare the returned columns and rows against an independently reviewed query on the same dataset. Set `ordered: true` when row order is part of the answer. Truncated results fail comparison. Use `--fail-on-error` to make failures exit nonzero in CI. Only use trusted, reviewed benchmark files; reference SQL executes against the selected database. A null `result_accuracy` means no reference cases were scored, not that answers are correct. Run the actual production model and representative PostgreSQL data separately from the offline SQLite fallback benchmark.

## Config (env)

| Var | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg2://nipinmishra@/local_db?host=/tmp` | Code default is the demo DB; set it to the `nyc` database for the app (`postgresql+psycopg2://USER@/nyc?host=/tmp`). TCP form `postgresql+psycopg2://USER:PASS@localhost:5432/nyc` also works |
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

For production, set `AUTH_ENABLED=true` and issue separate long random keys for
the `analyst` (chat) and `admin` (dashboard) roles. Send each key in
`X-API-Key`. The browser key setting is only suitable for an internal demo;
put public-facing authentication at a server-side gateway or SSO proxy.

Mutations are disabled by default. To use the human-reviewed admin mutation
workflow, set both `AUTH_ENABLED=true` and `ENABLE_MUTATIONS=true`, configure
an `admin` API key, inspect the preview response, then send its `proposal_id`
to the confirm endpoint with `confirmation` exactly equal to `APPLY`.
| `FRONTEND_ORIGIN` | http://localhost:3000 | CORS |

Set `APP_ENV=production` for a deployment. Startup then rejects missing API
authentication, a localhost browser origin, deterministic fallback, or an
unconfigured local model instead of quietly starting in an insecure mode.

## Semantic layer

Everything domain-specific is configuration in one YAML file per deployment
(`backend/semantic/default.yaml` for the bundled demo store): approved tables and
columns with descriptions, synonyms and allowed values, governed metric formulas,
Question→SQL examples, the default date column and business time zone, and the
help-text wording. With `column_policy: catalog`, columns not listed are invisible
to the agent and rejected in SQL, so new database columns stay hidden until approved.
Examples are checked against the SQL policy on load; failing ones are dropped.

To connect another database:

```bash
cd backend
TABLE_PREFIX= DATABASE_URL=... python -m scripts.generate_semantic_layer --output semantic/acme.yaml
# review: describe columns, delete anything not approved, add metrics/examples,
# set time.default and legacy_rules: false
SEMANTIC_LAYER_PATH=semantic/acme.yaml SEMANTIC_STRICT=true uvicorn app.main:app --port 8001
```

The generator leaves out policy-sensitive columns and anything that looks like
personal data (email, phone, address, ...) and reports them for manual review.

Column names and enum values in the layer also count as defined vocabulary: a question
such as "How many preferred customers do we have?" or "customers by location type (condo,
apartment)" is answered, not sent back for clarification. Genuinely vague requests ("recent
sales", "top customers", "compare them") still get a clarifying question.

## Guardrails

All guardrail policy lives in `backend/app/guardrails/policy.yaml` (sensitive columns,
allowed functions, limits, PII and prompt-injection patterns). Every refusal returns a
stable `error_code` and `request_id`; raw errors go only to logs and the audit table.

```bash
cd backend
python -m scripts.run_benchmark --suite redteam --fail-on-error   # adversarial suite (43 cases)
python -m scripts.grants --verify --database-url "$OWNER_URL"      # check DB-level column grants, rolled back
python -m scripts.grants --apply  --database-url "$OWNER_URL"      # create datagenie_query / datagenie_app grants
python -m scripts.grants --verify --database-url "$OWNER_URL"      # prove least privilege on the active dataset (rolled back)
python -m scripts.export_feedback_cases                            # 👎 answers -> review candidates
python -m scripts.export_feedback_cases --rating up                # 👍 answers -> example candidates
python -m scripts.promote_reviewed --cases benchmark/feedback_candidates.yaml   # reviewed -> golden (checked)
python -m scripts.promote_reviewed --examples benchmark/example_candidates.yaml # approved -> verified examples
```

In Docker, `data/init/04_grants.sql` (generated by `scripts/grants.py`) gives the API's
query role column-level `SELECT` on approved columns only, so personal-data columns
are refused by Postgres even if application validation were bypassed.

## Layout

```
backend/app/{main,graph,classifier,schema_introspection,schema_retrieval,metrics,llm,fallback_sql,sql_validation,db,visualization,answer,conversation_store,config,tables,schemas,logging_config}.py
backend/semantic/{nyc,tpcds,default}.yaml              # semantic layers: NYC (app), TPC-DS and dg_* demo (tests)
backend/scripts/{load_nyc,load_tpcds,seed_db,run_benchmark,golden,redteam,release_gate,grants,load_test}.py
backend/benchmark/{golden_nyc,everyday_nyc,hard_nyc,golden,golden_demo,redteam_nyc,redteam_tpcds,redteam,questions}.yaml
backend/tests/test_*.py
frontend/{app/{page,layout,globals.css},components/{ChatMessage,ClarificationCard,SqlPreview,QueryDetails,ChartView,DataTable}.tsx,lib/{api,types}.ts}
```

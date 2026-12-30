# Architecture

How Data Genie turns a question into a checked answer. The examples about revenue, channels and inventory use the
[TPC-DS dataset](DATASETS.md#alternative-tpc-ds-retail-warehouse); the machinery is the same for every dataset.

## Overview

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

## Governed semantic model

The `semantic_model` section declares 12 facts,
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

## Answering loop

Code: `app/agent.py`; setting: `AGENT_LOOP` (on by default with a hosted model).

Instead of writing one query and hoping, the model works in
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

## Candidates and cross-checks

Used without the answering loop. With `SQL_CANDIDATES=2`, compiled SQL is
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

## Checks after execution

Code: `app/answer_checks.py` (no model calls).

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

## Learning loop

Code: `app/verified_bank.py`; runbook: `bad-answers`.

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

## Cost and latency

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

## Code layout

```
backend/app/{main,graph,classifier,schema_introspection,schema_retrieval,metrics,llm,fallback_sql,sql_validation,db,visualization,answer,conversation_store,config,tables,schemas,logging_config}.py
backend/semantic/{nyc,tpcds,default}.yaml              # semantic layers: NYC (app), TPC-DS and dg_* demo (tests)
backend/scripts/{load_nyc,load_tpcds,seed_db,run_benchmark,golden,redteam,release_gate,grants,load_test}.py
backend/benchmark/{golden_nyc,everyday_nyc,hard_nyc,golden,golden_demo,redteam_nyc,redteam_tpcds,redteam,questions}.yaml
backend/tests/test_*.py
frontend/{app/{page,layout,globals.css},components/{ChatMessage,ClarificationCard,SqlPreview,QueryDetails,ChartView,DataTable}.tsx,lib/{api,types}.ts}
```

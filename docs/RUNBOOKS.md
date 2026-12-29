# Data Genie runbooks

Every alert in `deploy/prometheus/alerts.yml` points to a section here. Each
section says how to confirm the problem, how to stop the damage, and how to fix it.

Useful at any time:

```bash
curl -s $API/readyz                      # model, database, migrations, kill switch, shared state
curl -s $API/metrics | grep datagenie_   # live counters (scrape target)
python -m scripts.migrate --status       # database migration version
```

`$API` is the API service address inside the cluster; it is not published to users.
Admin endpoints need an admin identity: an OIDC user in `OIDC_ADMIN_GROUPS`, or
an `X-API-Key` with the `admin` role.

---

## kill-switch

**Use it when:** answers may be wrong or unsafe and you need SQL generation off
**now**. Examples: a model or prompt regression, a suspected data exposure, or the
database under strain. Help, small talk and table browsing keep working. Users see
"Data questions are temporarily turned off" plus your reason.

```bash
# off (shared by every worker and replica when REDIS_URL is set)
curl -X POST $API/api/admin/kill-switch -H "Authorization: Bearer $ADMIN_TOKEN" \
     -H 'Content-Type: application/json' -d '{"enabled": false, "reason": "model incident"}'
# back to the configured value
curl -X POST $API/api/admin/kill-switch -H "Authorization: Bearer $ADMIN_TOKEN" \
     -H 'Content-Type: application/json' -d '{"enabled": null}'
```

Without Redis the runtime switch reaches only the process that received the call.
For a durable off switch, set `SQL_GENERATION_ENABLED=false` and restart. Every
use is recorded in the admin audit trail (`GET /api/dashboard/admin-audit`).

## model-down

**Signals:** `DataGenieModelTimeouts`, `DataGenieAvailabilityBurn`. In `/readyz`,
`mode` is not `llm`. Rising `datagenie_guardrail_total{code="llm_unavailable"}`
means the circuit breaker is open.

1. Confirm: `curl $LLM_BASE_URL/api/tags` from the API host. Is the model listed?
   Check GPU memory: is another model resident and competing?
2. Contain:
   - If `LLM_FALLBACK_MODEL` / `LLM_FALLBACK_BASE_URL` are set, traffic is
     already moving to the fallback. Check `datagenie_llm_calls_total{provider}`.
   - If not, and policy allows a hosted model, users can pick Gemini in the model
     switch. You can also set `LLM_PROVIDER=gemini` and restart.
   - Otherwise turn on the [kill switch](#kill-switch) with a clear reason.
3. Fix: restart the inference service, then re-pull the pinned model
   (`ollama pull <model>`; compose: `docker compose up model-pull`). The breaker
   closes by itself after `LLM_BREAKER_COOLDOWN_SECONDS` once calls succeed.

## slow-answers

**Signal:** `DataGenieLatencySLO`, meaning p95 is over 15 s.

1. Find the slow step. Use `datagenie_node_seconds` by `node`:
   - `generate` / `repair` / `classify` point at the model;
   - `execute` points at the database.
2. Model-bound:
   - Check GPU contention, as in [model-down](#model-down).
   - Look at `datagenie_llm_calls_total` per question. Rising repairs mean a
     prompt or semantic-layer change is producing invalid SQL. Compare against the
     last release-gate report.
3. Database-bound: see [db-slow](#db-slow).

## db-slow

**Signals:**
- `execute` node latency up;
- `datagenie_guardrail_total{code="cost_exceeded"|"db_busy"}` rising;
- statement timeouts in the logs.

1. Confirm on the database: `pg_stat_activity` for `datagenie_query`, and lock
   waits.
2. Contain:
   - Lower `MAX_QUERY_COST` (or the per-role `MAX_QUERY_COST_BY_ROLE`) and
     `DB_MAX_CONCURRENT_QUERIES`, then restart. Expensive plans are refused before
     they run.
   - In an emergency, use the [kill switch](#kill-switch).
3. Fix: point the query role at a read replica or at curated views
   (PRODUCTION_READINESS.md, Phase 2.2). Add indexes for the columns the
   semantic layer marks as filters.

## capacity

**Signal:** `DataGenieLoadShedding`. Requests are getting fast 503s because a
process is at `MAX_INFLIGHT_REQUESTS`.

- Shedding is working as designed. It beats every user waiting minutes.
- To add capacity, add API replicas only if the model has headroom. The model
  budget (`LLM_MAX_CONCURRENCY`, shared through Redis) is usually the limit.
  Otherwise add inference capacity: another GPU host as `LLM_FALLBACK_BASE_URL`,
  or a larger GPU.
- Re-measure with `python -m scripts.load_test` and update the published capacity.

## api-down

**Signal:** `DataGenieDown`.

1. Check container status, and the health check (`/healthz`).
2. Common causes:
   - Startup refused because the model is missing (`STARTUP_REQUIRE_MODEL`).
     The log says `refusing to start`.
   - Migrations are pending: `/readyz` says so. Run
     `python -m scripts.migrate` with the owner role.
   - The semantic layer doesn't match the database (`SEMANTIC_STRICT`). The log
     names the table or column. Fix the layer or the database, then redeploy.

## bad-answers

**Signal:** `DataGenieThumbsDown`, over 10% thumbs-down.

1. Run `python -m scripts.export_feedback_cases`. It merges new 👎 answers
   into `benchmark/feedback_candidates.yaml`; re-running keeps your edits.
2. Triage weekly, with someone who knows the data:
   - confirm each case was really wrong;
   - set `category` to a golden stratum;
   - write reference SQL. `suggested_reference_sql` is the other reading the
     app found, so check it rather than copying it;
   - set `needs_review: false`.
3. Run `python -m scripts.promote_reviewed --cases benchmark/feedback_candidates.yaml`
   (`--dry-run` first). It checks each case and appends it to the golden file:
   - the reference runs and returns data;
   - the case is not a duplicate;
   - no verified example answers it.

   Rejected cases stay in the file with the reason.
4. Correct answers can become verified examples. An admin can use "Save" in
   the answer's Details panel. Or run `--rating up` on the export, set
   `approve: true`, and run `promote_reviewed --examples
   benchmark/example_candidates.yaml`. They go to
   `semantic/tpcds.examples.yaml`, which takes effect without a restart.
   Delete an entry there to withdraw it.
5. Fix the cause: usually a semantic-layer gap (missing synonym, metric or
   description), sometimes the model. Then run `python -m scripts.release_gate`
   before deploying.

## data-refresh

The Data page says the last update did not finish, or the "last updated" time is old.

1. `GET /api/data-refresh` shows the last sync, whether one is running, and the last error.
   The API log line `dataset refresh failed` has the reason. A failed sync is retried after 30 minutes.
2. Run it by hand from `backend/` to see every step:
   `python -m scripts.load_nyc --refresh --database-url "postgresql://$USER@/nyc?host=/tmp"`.
   A database lock lets only one sync run at a time, and a sync that stops halfway loses nothing:
   feeds already finished stay updated, the others start again from the same point.
3. Source limits (HTTP 429): set `SOCRATA_APP_TOKEN` (free) or lower `--workers`.
4. If the source changed a column, the load stops with the column's name: update the feed in `scripts/load_nyc.py`.
5. `--replace` rebuilds the dataset from scratch. It does not touch tables people created (schema `user_tables`).

## data-exposure

**Signals:** `DataGenieGuardrailSpike`, or a report that someone saw data they
shouldn't have.

1. Contain immediately with the [kill switch](#kill-switch).
2. Investigate:
   - The request log (`/api/dashboard/logs`) has question, SQL, principal, model
     and guardrail codes.
   - The admin audit trail shows who viewed audit data.
   - Logs are JSON with `request_id` and `principal`; question text is redacted
     in production.
3. Check the database layer independently of the app:
   `python -m scripts.grants --verify --database-url <owner url>`. The query role
   must be denied on sensitive and unapproved columns.
4. Fix:
   - Remove the column from the semantic layer, or add it to
     `guardrails/policy.yaml` `sensitive_columns`.
   - Regenerate and apply the grants: `python -m scripts.grants --apply ...`.
   - Add a red-team case. Then run the release gate.
5. Follow your incident and notification process for personal data.

## Model or prompt rollback

Models, prompts, the semantic layer and the guardrail policy are all versioned
configuration, so a rollback is a redeploy of the previous values:

- **Model:** set `LLM_MODEL` back to the previous tag (pinned by digest in the
  inference service), then restart. Caches are keyed by provider and model, so
  answers from the bad model are not served.
- **Semantic layer:** `git revert` the YAML change and redeploy. The schema
  version includes the layer digest, so caches invalidate.
- **Policy or prompts:** `git revert` and redeploy.

Before rolling forward again, run `python -m scripts.release_gate`.

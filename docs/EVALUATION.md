# Tests and evaluation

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

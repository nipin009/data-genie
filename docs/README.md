# Data Genie documentation

| Document | What it is for |
|---|---|
| [../README.md](../README.md) | Quickstart, configuration, architecture |
| [../PRODUCTION_READINESS.md](../PRODUCTION_READINESS.md) | Production-readiness plan and status of each item |
| [RUNBOOKS.md](RUNBOOKS.md) | What to do for each alert: model down, slow answers, data exposure, kill switch, rollback |
| [MODEL_SELECTION.md](MODEL_SELECTION.md) | Golden-set results per model and the decision record |
| [../deploy/prometheus/alerts.yml](../deploy/prometheus/alerts.yml) | SLO recording rules and alerts |
| [../TEXT_TO_SQL_PRODUCTION.md](../TEXT_TO_SQL_PRODUCTION.md) | Background: text-to-SQL production practices and cost-aware routing |
| [../plan.md](../plan.md), [../workflow.md](../workflow.md) | Earlier guardrail plan and workflow notes (historical) |

Evaluation assets live in `backend/benchmark/`:
- `golden.yaml` is the release-gate set (reference SQL, result comparison);
- `redteam.yaml` holds adversarial cases;
- `questions.yaml` is the original smoke corpus.

Run output goes to `backend/benchmark/results/`, which git ignores.

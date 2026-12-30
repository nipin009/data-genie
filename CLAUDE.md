# Data Genie

Text-to-SQL chat app. Backend: FastAPI + LangGraph in `backend/app/` (pipeline in `graph.py`).
Frontend: Next.js in `frontend/`. Full docs: `README.md`, ops runbooks: `docs/RUNBOOKS.md`.

## Dataset

- The app runs on **live NYC Open Data** (19 tables, ~14.6M rows since 2025-01-01) in local Postgres database `nyc`
  (Homebrew Postgres 16, socket `/tmp`). Load: `python -m scripts.load_nyc --replace`; daily sync: `--refresh`
  (the API does it when `DATA_REFRESH_HOURS` is set). Semantic layer: `backend/semantic/nyc.yaml` (`time.live: true`,
  so "today" is the real date).
- Tables people create on the Data page live in schema `user_tables` of the same database (`app/user_tables.py`).
  They are user data: never drop or empty them.
- Chat can change those tables too (`app/table_changes.py`), but only after the person approves the proposal. Keep it
  that way: the model must never be able to approve, and dataset tables stay read-only.
- Chat history (`datagenie_*` tables) is in the `tpcds` database (`APP_DATABASE_URL`).
- **TPC-DS** (24 tables, ~19.5M rows, database `tpcds`, `backend/semantic/tpcds.yaml`, fixed "today" 2003-01-02) is the
  alternative dataset. Regenerate with `python -m scripts.load_tpcds --replace`.
- The small `dg_*` demo schema (`backend/semantic/default.yaml`) is only the offline test fixture;
  `tests/conftest.py` pins it. Its tables were dropped from `local_db`; `scripts/seed_db.py` recreates them.
- `local_db` also holds another app's `daily_hustle_*` tables and Data Genie's own `datagenie_*` chat
  history: never touch those.

## Commands (from `backend/`, venv `.venv`)

```bash
python -m pytest -q -p no:warnings     # offline, no DB or model needed
ruff check .
python -m scripts.run_benchmark --suite golden --provider gemini   # 44 NYC questions (TPC-DS: 116, ~45 min on free tier)
python -m scripts.run_benchmark --suite golden --provider gemini --questions-file benchmark/everyday_nyc.yaml --split dev --max-requests 90   # everyday wording
python -m scripts.run_benchmark --suite redteam                    # must be 100%
python -m scripts.grants --verify --database-url "postgresql+psycopg2://$USER@/nyc?host=/tmp"
uvicorn app.main:app --port 8001       # API; frontend: cd frontend && npm run dev (port 3000)
```

Benchmark files follow the active semantic layer (`scripts/redteam.dataset_file`):
`golden_nyc.yaml` / `redteam_nyc.yaml` for NYC, `golden.yaml` / `redteam_tpcds.yaml` for TPC-DS, `golden_demo.yaml` / `redteam.yaml` for the demo schema.

## Answering loop

`app/agent.py` (with a hosted model): the model looks values up, tries queries, checks the rows, then answers; code
keeps the guardrails. Don't send rows of created tables through it. In `everyday_nyc.yaml` and `hard_nyc.yaml`, tune only on `split: dev`;
never adjust prompts, guidance or synonyms to `heldout` questions.

## Working rules

- Use the **Gemini** provider for test and benchmark runs. Don't load local Ollama models or run long local-model
  jobs unless asked: the user wants RAM kept free.
- The Gemini key is free tier: 15 requests/min and 500 requests/day per model. Keep `GEMINI_REQUESTS_PER_MINUTE`
  at 12–14. A full golden run uses most of a day's quota; when it is used up the run stops and `--resume` finishes it.
- Never print or log `GOOGLE_API_KEY` or other secrets from `.env`.
- Don't commit or push unless asked.
- Changes to semantic understanding belong in the semantic layer YAML (guidance, synonyms, enums)
  before code. Add a regression test in `backend/tests/` for every behaviour fix.

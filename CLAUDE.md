# Data Genie

Text-to-SQL chat app. Backend: FastAPI + LangGraph in `backend/app/` (pipeline in `graph.py`).
Frontend: Next.js in `frontend/`. Full docs: `README.md`, ops runbooks: `docs/RUNBOOKS.md`.

## Dataset

- The app runs on **TPC-DS** (scale 1: 24 tables, ~19.5M rows) in local Postgres database `tpcds`
  (Homebrew Postgres 16, socket `/tmp`). Regenerate with `python -m scripts.load_tpcds --replace`.
- Its semantic layer is `backend/semantic/tpcds.yaml`: approved columns, metrics, guidance notes and a
  fixed business "today" (`time.as_of: 2003-01-02`, so "last year" = 2002).
- The small `dg_*` demo schema (`backend/semantic/default.yaml`) is only the offline test fixture;
  `tests/conftest.py` pins it. Its tables were dropped from `local_db`; `scripts/seed_db.py` recreates them.
- `local_db` also holds another app's `daily_hustle_*` tables and Data Genie's own `datagenie_*` chat
  history: never touch those.

## Commands (from `backend/`, venv `.venv`)

```bash
python -m pytest -q -p no:warnings     # offline, no DB or model needed
ruff check .
python -m scripts.run_benchmark --suite golden --provider gemini   # 116 TPC-DS questions, ~45 min on free tier
python -m scripts.run_benchmark --suite redteam                    # must be 100%
python -m scripts.grants --verify --database-url "postgresql+psycopg2://$USER@/tpcds?host=/tmp"
uvicorn app.main:app --port 8001       # API; frontend: cd frontend && npm run dev (port 3000)
```

Benchmark files follow the active semantic layer (`scripts/redteam.dataset_file`):
`golden.yaml` / `redteam_tpcds.yaml` for TPC-DS, `golden_demo.yaml` / `redteam.yaml` for the demo schema.

## Working rules

- Use the **Gemini** provider for test and benchmark runs. Don't load local Ollama models or run long local-model
  jobs unless asked: the user wants RAM kept free.
- The Gemini key is free tier: 15 requests/min and 500 requests/day per model. Keep `GEMINI_REQUESTS_PER_MINUTE`
  at 12–14. A full golden run uses most of a day's quota; when it is used up the run stops and `--resume` finishes it.
- Never print or log `GOOGLE_API_KEY` or other secrets from `.env`.
- Don't commit or push unless asked.
- Changes to semantic understanding belong in the semantic layer YAML (guidance, synonyms, enums)
  before code. Add a regression test in `backend/tests/` for every behaviour fix.

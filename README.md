<div align="center">

# Data Genie

**Ask your database a question in plain English. Get a checked answer, a chart and the SQL behind it.**

[![CI](https://github.com/nipin009/data-genie/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/nipin009/data-genie/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Next.js 14](https://img.shields.io/badge/Next.js-14-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)

<a href="https://cdn.jsdelivr.net/gh/nipin009/data-genie@main/docs/demo/demo.mp4"><img src="docs/images/demo-preview.webp" alt="Data Genie demo: questions about New York City and their answers" width="840"></a>

**[▶ Watch the full demo with sound (2 min 10 s)](https://cdn.jsdelivr.net/gh/nipin009/data-genie@main/docs/demo/demo.mp4)**

[Features](#features) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Safety](#safety) · [Documentation](#documentation)

</div>

---

Data Genie is a text-to-SQL chat app. It works out what a question means, writes the SQL, checks it, runs it read-only
and explains the result. It ships with **live New York City open data**: 19 related tables and about 14.6 million rows
since January 2025, covering 311 requests, vehicle crashes, restaurant inspections, housing and building permits.

Some questions to try:

- *How many complaints were about roosters?* Then: *Which borough has the most?*
- *Are more people killed in crashes walking or driving?*
- *Chart noise complaints by hour of the day.*
- *For each borough compare 311 complaints, crashes, housing violations and permits per 100,000 residents in 2026.*

## Features

| | |
|---|---|
| **Checks before it answers** | With a hosted model, it looks values up in the data, runs queries, reads the rows and corrects itself before replying. |
| **Real conversations** | Follow-ups keep their context, and ambiguous questions get a clarifying question instead of a guess. |
| **Charts and tables** | Picks a suitable chart, with table view and PNG or CSV export. |
| **Nothing hidden** | Every answer can show its SQL, a plain-English explanation, its assumptions and a confidence level. |
| **Your own tables** | Create a table or import a CSV, then combine it with the city data. Changes asked for in chat need your approval. |
| **Works with your database** | One YAML file describes the tables, metrics and vocabulary. A generator drafts it from your schema. |
| **Hosted or local models** | Google Gemini, or Ollama to keep everything on your own machine. |

<table>
  <tr>
    <td width="33%"><img src="docs/images/chart.jpg" alt="Line chart of noise complaints by hour, peaking at 10 p.m."></td>
    <td width="33%"><img src="docs/images/explain.jpg" alt="An answer with its SQL explained in plain English"></td>
    <td width="33%"><img src="docs/images/approve.jpg" alt="A proposed new table shown with its rows for approval"></td>
  </tr>
  <tr>
    <td align="center">Charts from one sentence</td>
    <td align="center">SQL explained in plain English</td>
    <td align="center">Table changes wait for approval</td>
  </tr>
</table>

## Quick start

**You need** Python 3.12, Node 20, PostgreSQL 16, and either a
[Gemini API key](https://aistudio.google.com/apikey) (the free tier works) or [Ollama](https://ollama.com).

**1. Install the backend and load the data**

```bash
git clone https://github.com/nipin009/data-genie.git
cd data-genie/backend
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp ../.env.example ../.env

createdb -h /tmp nyc
python -m scripts.load_nyc --replace --database-url "postgresql://$USER@/nyc?host=/tmp"
```

The load downloads every row since January 2025 from NYC Open Data, so it takes a while. `/tmp` is the socket folder of
Homebrew Postgres; on other systems use your own host.

**2. Set these values in `.env`**, replacing the ones already there

```ini
DATABASE_URL=postgresql+psycopg2://YOUR_USER@/nyc?host=/tmp
TABLE_PREFIX=
SEMANTIC_LAYER_PATH=backend/semantic/nyc.yaml
DATA_REFRESH_HOURS=24

LLM_PROVIDER=gemini
GOOGLE_API_KEY=your-key
GEMINI_REQUESTS_PER_MINUTE=14
```

To run fully locally instead, run `ollama pull qwen2.5:7b` and set `LLM_PROVIDER=ollama` (about 5 GB of RAM while loaded).

**3. Start the API**

```bash
python -m scripts.migrate
uvicorn app.main:app --reload --port 8001
```

**4. Start the web app** in a second terminal, from the project folder

```bash
cd frontend
npm install
npm run dev
```

Open <http://localhost:3000> and ask something. For Docker, single sign-on and production settings, see
[Deployment](docs/DEPLOYMENT.md).

## How it works

```mermaid
flowchart TD
    Q([Question]) --> C{Understand}
    C -->|ambiguous| A[Ask back]
    C -->|unrelated or unsupported| D[Explain why not]
    C -->|in scope| R[Find tables,<br/>metrics and values]
    R --> G[Write SQL]
    G --> V{Validate}
    V -->|problem| G
    V -->|safe| E[(Run read-only)]
    E --> K{Check the rows}
    K -->|not right yet| G
    K -->|good| O([Answer, chart and SQL])
```

The backend is FastAPI and LangGraph, with SQLGlot parsing every query. The frontend is Next.js, TypeScript, Tailwind and
Recharts. Business meaning lives in a [semantic layer](docs/ARCHITECTURE.md#semantic-layer), not in prompts scattered
through the code. See [Architecture](docs/ARCHITECTURE.md) for the full design.

## Safety

- **Read-only by design.** Only a single `SELECT` on approved tables, columns and functions is accepted, and it runs in a
  read-only transaction with time, cost and row limits.
- **People approve changes.** The model can propose changes to tables you created, never apply them. The main dataset
  cannot be changed from chat.
- **Personal data stays out.** The loader never downloads phone numbers, owner names or apartment numbers, and columns
  marked sensitive are refused.
- **Tested against attacks.** A red-team suite of injection, data-exposure and write attempts must pass 100% before release.

With Gemini, your question, the schema and rows from the queries it tries are sent to Google. Rows from tables you created
are not. Use Ollama, or set `AGENT_LOOP=off`, to keep rows on your machine.

## Testing

```bash
cd backend
python -m pytest -q       # offline: no database or model needed
ruff check .
python -m scripts.run_benchmark --suite golden --provider gemini   # accuracy against reference SQL
python -m scripts.run_benchmark --suite redteam                    # must be 100%
```

[Tests and evaluation](docs/EVALUATION.md) covers the question sets, scoring and the release gate.

## Documentation

| Guide | What's inside |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Answering loop, semantic layer, guardrails, code layout |
| [Datasets](docs/DATASETS.md) | NYC data, your own tables, the TPC-DS alternative |
| [Configuration](docs/CONFIGURATION.md) | Every environment variable |
| [API](docs/API.md) | HTTP endpoints |
| [Deployment](docs/DEPLOYMENT.md) | Docker Compose and single sign-on |
| [Tests and evaluation](docs/EVALUATION.md) | Benchmarks, red-team suite, release gate |
| [Runbooks](docs/RUNBOOKS.md) | What to do when something goes wrong |
| [Production readiness](PRODUCTION_READINESS.md) | Hardening plan and status |

## License

[MIT](LICENSE). City data comes from [NYC Open Data](https://opendata.cityofnewyork.us/). This project is not affiliated
with the City of New York.

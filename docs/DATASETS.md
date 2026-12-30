# Datasets

## Live NYC Open Data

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

## Alternative: TPC-DS retail warehouse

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
- **Governed semantic model.** 12 facts, 31 dimensions and 37 measures; see
  [Architecture](ARCHITECTURE.md#governed-semantic-model).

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

# API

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

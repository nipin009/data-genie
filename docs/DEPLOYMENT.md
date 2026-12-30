# Deployment

## Docker Compose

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

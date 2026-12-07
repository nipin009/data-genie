#!/bin/sh
# Create the API's database roles with passwords from the environment (a secret
# store in real deployments). No password is ever written in a SQL file.
#   datagenie_query: column-level SELECT on approved columns (04_grants.sql)
#   datagenie_app:   DML on datagenie_* tables (granted by scripts/migrate.py)
set -eu
: "${QUERY_DB_PASSWORD:?QUERY_DB_PASSWORD must be set}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v query_pw="$QUERY_DB_PASSWORD" -v app_pw="$APP_DB_PASSWORD" <<'SQL'
SELECT 'CREATE ROLE datagenie_query LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'datagenie_query') \gexec
SELECT 'CREATE ROLE datagenie_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'datagenie_app') \gexec
ALTER ROLE datagenie_query PASSWORD :'query_pw';
ALTER ROLE datagenie_app PASSWORD :'app_pw';
SELECT format('GRANT CONNECT ON DATABASE %I TO datagenie_query, datagenie_app', current_database()) \gexec
SQL

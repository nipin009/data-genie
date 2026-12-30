# syntax=docker/dockerfile:1
# ---- build: compile wheels (psycopg2 from source against libpq) ----
FROM python:3.12-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev libpq-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY requirements.txt .
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements.txt

# ---- tools: seed data and checks (docker compose run --rm seed); not the API image ----
FROM python:3.12-slim AS tools
RUN useradd --create-home --uid 10001 datagenie
WORKDIR /code
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY --chown=datagenie:datagenie . .
USER datagenie

# ---- runtime: no compiler, no test tools, non-root ----
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 datagenie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_ENV=production
WORKDIR /code
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index /wheels/* && rm -rf /wheels
COPY --chown=datagenie:datagenie app ./app
COPY --chown=datagenie:datagenie semantic ./semantic
COPY --chown=datagenie:datagenie scripts ./scripts
COPY --chown=datagenie:datagenie benchmark ./benchmark
COPY --chown=datagenie:datagenie data ./data
COPY --chown=datagenie:datagenie gunicorn.conf.py ./
USER datagenie
EXPOSE 8001
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8001/healthz || exit 1
CMD ["gunicorn", "app.main:app", "-c", "gunicorn.conf.py"]

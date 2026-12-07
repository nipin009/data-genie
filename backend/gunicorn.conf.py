"""Gunicorn settings for the API image (uvicorn workers).

Each worker is a separate process with its own in-memory first-layer caches;
set REDIS_URL so rate limits, caches and the model concurrency budget are shared
across workers and replicas.
"""
import os

bind = os.getenv("BIND", "0.0.0.0:8001")
worker_class = "uvicorn.workers.UvicornWorker"
workers = int(os.getenv("WEB_CONCURRENCY", "2"))
# A question can wait on the model for up to REQUEST_DEADLINE_SECONDS; give it room.
timeout = int(os.getenv("GUNICORN_TIMEOUT", "150"))
graceful_timeout = 30
keepalive = 5
# Recycle workers periodically to bound memory growth.
max_requests = int(os.getenv("GUNICORN_MAX_REQUESTS", "2000"))
max_requests_jitter = 200
accesslog = "-"
errorlog = "-"
forwarded_allow_ips = os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1")

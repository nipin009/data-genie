import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
# Existing regression tests intentionally exercise the offline compatibility
# mode. Production defaults to a local Ollama model for generic Text-to-SQL.
os.environ["ALLOW_DETERMINISTIC_FALLBACK"] = "true"
os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "0")
os.environ.setdefault("VALUE_INDEX_WARM_ON_STARTUP", "false")
# Unit tests run against the bundled dg_* fixture schema and its semantic layer,
# whatever dataset the local .env points the app at (e.g. TPC-DS).
os.environ["SEMANTIC_LAYER_PATH"] = os.path.join(os.path.dirname(__file__), "..", "semantic", "default.yaml")
os.environ.setdefault("TABLE_PREFIX", "dg_")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://nipinmishra@/local_db?host=/tmp")
# Tests swap DATABASE_URL for temporary databases; a separate history database or a
# scheduled refresh in the local .env must not receive their writes.
os.environ["APP_DATABASE_URL"] = ""
os.environ["DATA_REFRESH_HOURS"] = "0"
# The answering loop has its own tests, which turn it on; the others exercise the single-pass pipeline.
os.environ["AGENT_LOOP"] = "off"

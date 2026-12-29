"""Keep a live dataset fresh while the app runs.

With ``DATA_REFRESH_HOURS`` set, a background thread checks whether the last
sync (``datagenie_sync_state``, written by scripts/load_nyc.py) is older than
that and runs the incremental loader in a separate process. A computer that was
off catches up when the app starts. The loader holds a database lock, so
several workers never sync at once. The Data page can also start one.
"""
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy import inspect, text

from .config import get_settings
from .db import get_mutation_engine
from .logging_config import log

BACKEND = Path(__file__).resolve().parents[1]
CHECK_SECONDS = 300
RETRY_SECONDS = 1800  # after a failed sync (offline, source down)
TIMEOUT_SECONDS = 3600
_lock = threading.Lock()
_running = False
_last_error: Optional[str] = None
_failed_at = 0.0


def last_sync() -> Optional[datetime]:
    """When every feed was last checked, or None when this dataset has no sync state."""
    engine = get_mutation_engine()
    if engine.dialect.name != "postgresql" or not inspect(engine).has_table("datagenie_sync_state"):
        return None
    with engine.connect() as conn:
        return conn.execute(text("SELECT min(synced_at) FROM datagenie_sync_state")).scalar()


def status() -> Dict[str, Any]:
    synced = last_sync()
    return {"live": synced is not None, "last_synced_at": synced.isoformat() if synced else None,
            "refresh_hours": get_settings().DATA_REFRESH_HOURS or None, "running": _running, "error": _last_error}


def _command() -> list:
    return [sys.executable, "-m", "scripts.load_nyc", "--refresh"]


def _run() -> None:
    global _running, _last_error, _failed_at
    try:
        url = get_mutation_engine().url.render_as_string(hide_password=False)
        # The URL goes through the environment: it can hold a password, and arguments are visible to other users.
        done = subprocess.run(_command(), cwd=BACKEND, env={**os.environ, "NYC_DATABASE_URL": url},
                              capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
        output = (done.stdout + "\n" + done.stderr).strip().splitlines()
        if done.returncode:
            raise RuntimeError(output[-1] if output else f"exit code {done.returncode}")
        log.info("dataset refreshed: %s", "; ".join(line.strip() for line in output[-9:]))
        _last_error, _failed_at = None, 0.0
        from .cache import bump_data_epoch
        from .entity_resolution import clear_entity_cache
        clear_entity_cache()
        bump_data_epoch()
    except Exception as exc:
        log.warning("dataset refresh failed: %s", exc)
        _last_error, _failed_at = "The last update did not finish. The data shown is from the previous one.", \
            time.monotonic()
    finally:
        with _lock:
            _running = False


def start() -> bool:
    """Start a refresh in the background; False when one is already running here."""
    global _running
    with _lock:
        if _running:
            return False
        _running = True
    threading.Thread(target=_run, name="data-refresh", daemon=True).start()
    return True


def due(now: Optional[datetime] = None) -> bool:
    hours = get_settings().DATA_REFRESH_HOURS
    if hours <= 0 or (_failed_at and time.monotonic() - _failed_at < RETRY_SECONDS):
        return False
    synced = last_sync()
    return synced is not None and ((now or datetime.now(timezone.utc)) - synced).total_seconds() >= hours * 3600


def watch(stop: threading.Event) -> None:
    """Scheduler loop, started with the app."""
    while True:
        try:
            if due():
                start()
        except Exception:
            log.warning("dataset refresh check failed", exc_info=True)
        if stop.wait(CHECK_SECONDS):
            return

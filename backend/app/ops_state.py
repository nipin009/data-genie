"""Runtime operational controls: the kill switch.

The configured value (SQL_GENERATION_ENABLED) is the default; an admin can
override it at runtime. With REDIS_URL the override is shared by every worker
and replica immediately; without Redis it applies to this process only.
"""
import json
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from . import shared_state
from .config import get_settings

_lock = threading.Lock()
_local_override: Optional[Dict[str, Any]] = None


def kill_switch_state() -> Dict[str, Any]:
    raw = shared_state.get_flag("kill_switch")
    override = None
    if raw:
        try:
            override = json.loads(raw)
        except ValueError:
            override = None
    if override is None:
        with _lock:
            override = _local_override
    if override is not None:
        return {**override, "source": "runtime"}
    return {"enabled": bool(get_settings().SQL_GENERATION_ENABLED), "reason": "", "source": "config"}


def set_kill_switch(enabled: Optional[bool], reason: str = "", by: str = "") -> Dict[str, Any]:
    """enabled=None clears the runtime override (back to the configured value)."""
    global _local_override
    value = None if enabled is None else {
        "enabled": bool(enabled), "reason": (reason or "")[:200], "by": by,
        "at": datetime.now(timezone.utc).isoformat()}
    with _lock:
        _local_override = value
    shared_state.set_flag("kill_switch", None if value is None else json.dumps(value))
    return kill_switch_state()

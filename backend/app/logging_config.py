"""Central logging configuration."""
import logging
import sys


class _RequestContext(logging.Filter):
    """Adds the current request id and principal to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from .trace import current_trace
            trace = current_trace()
        except Exception:
            trace = None
        record.request_id = getattr(trace, "request_id", "") if trace is not None else ""
        record.principal = getattr(trace, "principal", "") if trace is not None else ""
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line for log pipelines. Message text is already
    redacted at the call sites (see ``redact``) where it could hold user input."""

    def format(self, record: logging.LogRecord) -> str:
        import json
        from datetime import datetime, timezone
        payload = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", "") or None,
            "principal": getattr(record, "principal", "") or None,
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging(level: str = "INFO", fmt: str = "text") -> logging.Logger:
    logger = logging.getLogger("datagenie")
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestContext())
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(request_id)s | %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


log = logging.getLogger("datagenie")


def redact(text, limit: int = 200) -> str:
    """User questions and generated SQL as they may appear in logs.

    With LOG_REDACT_TEXT (default on in production) only the length and a short
    hash are logged, so log storage never holds what users typed; the hash still
    lets an operator match log lines for one request.
    """
    import hashlib
    value = "" if text is None else str(text)
    try:
        from .config import get_settings
        settings = get_settings()
        enabled = settings.LOG_REDACT_TEXT if settings.LOG_REDACT_TEXT is not None else settings.APP_ENV == "production"
    except Exception:
        enabled = True
    if enabled:
        return f"<{len(value)} chars #{hashlib.sha256(value.encode('utf-8')).hexdigest()[:8]}>"
    return value[:limit]

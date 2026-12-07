"""Business time zone.

Relative dates ("last month", "last 30 days") are resolved in one explicit
zone, and the database session uses the same zone, so the server's local clock
and the database's CURRENT_DATE can never disagree about what "today" is.

Precedence: BUSINESS_TIMEZONE setting, then the semantic layer's
``time.timezone``, then UTC.
"""
from datetime import date, datetime
from typing import Optional

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore
    ZoneInfoNotFoundError = Exception  # type: ignore


def validate_timezone(name: str) -> str:
    if not name:
        raise ValueError("time zone must not be empty")
    if ZoneInfo is not None:
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {name!r}") from exc
    return name


def business_timezone() -> str:
    from .config import get_settings
    configured = getattr(get_settings(), "BUSINESS_TIMEZONE", "") or ""
    if configured:
        return configured
    try:
        from .semantic_layer import get_layer
        return get_layer().time.timezone or "UTC"
    except Exception:
        return "UTC"


def now(tz: Optional[str] = None) -> datetime:
    return datetime.now(ZoneInfo(tz or business_timezone()))


def today(tz: Optional[str] = None) -> date:
    """Business today: the semantic layer's ``time.as_of`` for a historical dataset, else the clock."""
    try:
        from .semantic_layer import get_layer
        as_of = get_layer().time.as_of
        if as_of:
            return date.fromisoformat(as_of)
    except Exception:
        pass
    return now(tz).date()

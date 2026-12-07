"""Authentication and role authorization.

Two credentials, checked in this order when AUTH_ENABLED:

1. ``Authorization: Bearer <JWT>`` from the company identity provider (OIDC:
   Okta, Entra ID, Google, Keycloak, ...). The token's signature is checked
   against the issuer's published keys (JWKS), plus issuer, audience and
   expiry. The principal is the token's subject, so every user has their own
   conversations and rate-limit bucket; roles come from a groups/roles claim.
   In the browser flow an auth proxy (oauth2-proxy, see docker-compose.sso.yml)
   logs the user in and passes the token; the browser never holds an API key.
2. ``X-API-Key`` for service-to-service callers (benchmarks, scripts). Keys are
   configured as ``secret:role`` pairs in API_KEYS.
"""
import hashlib
import hmac
import threading
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, Request, status

from .config import get_settings
from .logging_config import log


@dataclass(frozen=True)
class Identity:
    principal: str
    role: str
    timezone: Optional[str] = None


def role_for_key(candidate: Optional[str]) -> Optional[str]:
    """Return an authorized role for a configured key, without timing leaks."""
    if not candidate:
        return None
    for item in get_settings().API_KEYS.split(","):
        key, sep, role = item.strip().partition(":")
        if sep and key and role and hmac.compare_digest(candidate, key):
            return role.strip().lower()
    return None


# ---- OIDC -------------------------------------------------------------------
_jwks_lock = threading.Lock()
_jwks_clients: Dict[str, Any] = {}


def _jwks_client(url: str):
    import jwt
    with _jwks_lock:
        if url not in _jwks_clients:
            # Keys are cached and refreshed when a token names an unknown key id.
            _jwks_clients[url] = jwt.PyJWKClient(url, cache_keys=True, lifespan=3600, timeout=5)
        return _jwks_clients[url]


def _jwks_url(settings) -> str:
    if settings.OIDC_JWKS_URL:
        return settings.OIDC_JWKS_URL
    import httpx
    discovery = settings.OIDC_ISSUER.rstrip("/") + "/.well-known/openid-configuration"
    with _jwks_lock:
        cached = _jwks_clients.get("discovery:" + discovery)
    if cached:
        return cached
    url = httpx.get(discovery, timeout=5).json()["jwks_uri"]
    with _jwks_lock:
        _jwks_clients["discovery:" + discovery] = url
    return url


def _signing_key(token: str):
    """Seam for tests: the issuer's public key for this token."""
    return _jwks_client(_jwks_url(get_settings())).get_signing_key_from_jwt(token).key


def _claim_list(claims: Dict[str, Any], name: str) -> set:
    value: Any = claims
    for part in name.split("."):  # nested claims such as realm_access.roles
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, str):
        return {v.strip() for v in value.replace(",", " ").split() if v.strip()}
    if isinstance(value, (list, tuple)):
        return {str(v) for v in value}
    return set()


def _csv(value: str) -> set:
    return {v.strip() for v in (value or "").split(",") if v.strip()}


def identity_from_token(token: str) -> Identity:
    """Validate an OIDC JWT and map it to a principal and role. Raises HTTP 401/403."""
    import jwt
    settings = get_settings()
    try:
        claims = jwt.decode(
            token, _signing_key(token),
            algorithms=[a.strip() for a in settings.OIDC_ALGORITHMS.split(",") if a.strip()],
            audience=settings.OIDC_AUDIENCE or None,
            issuer=settings.OIDC_ISSUER,
            leeway=30,
            options={"require": ["exp", "iss", "sub"], "verify_aud": bool(settings.OIDC_AUDIENCE)},
        )
    except Exception as exc:  # any validation failure is a 401, with no token detail echoed
        log.info("rejected bearer token: %s", type(exc).__name__)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your sign-in is invalid or has expired.",
                            headers={"WWW-Authenticate": "Bearer"})
    groups = _claim_list(claims, settings.OIDC_ROLES_CLAIM)
    admin_groups, analyst_groups = _csv(settings.OIDC_ADMIN_GROUPS), _csv(settings.OIDC_ANALYST_GROUPS)
    if admin_groups & groups:
        role = "admin"
    elif not analyst_groups or analyst_groups & groups:
        role = "analyst"
    else:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your account is not in a group allowed to use Data Genie.")
    # Principal is per issuer + subject; never an email (which can be reassigned).
    principal = "oidc-" + hashlib.sha256(f"{claims['iss']}|{claims['sub']}".encode()).hexdigest()[:32]
    tz = claims.get("zoneinfo") if isinstance(claims.get("zoneinfo"), str) else None
    return Identity(principal, role, tz)


# ---- request entry points ----------------------------------------------------
def authenticate(request: Request) -> Identity:
    """Identity for a request; ``local`` when auth is disabled (development only)."""
    settings = get_settings()
    if not settings.AUTH_ENABLED:
        return Identity("local", "local")
    header = request.headers.get("Authorization", "")
    if settings.OIDC_ISSUER and header.lower().startswith("bearer "):
        return identity_from_token(header[7:].strip())
    key = request.headers.get("X-API-Key")
    role = role_for_key(key)
    if role:
        # Persist only a fingerprint, never the key itself.
        return Identity("key-" + hashlib.sha256(key.encode("utf-8")).hexdigest(), role)
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in, or send a valid X-API-Key.",
                        headers={"WWW-Authenticate": "Bearer" if settings.OIDC_ISSUER else "ApiKey"})


def authorize(identity: Identity, *allowed_roles: str) -> None:
    if identity.role == "local" or not allowed_roles or identity.role in allowed_roles:
        return
    raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role is not allowed to access this resource.")


async def require_role(request: Request, *allowed_roles: str) -> str:
    """Backward-compatible helper: authenticate, authorize and return the role."""
    identity = authenticate(request)
    authorize(identity, *allowed_roles)
    return identity.role


def principal_for_request(request: Request) -> str:
    try:
        return authenticate(request).principal
    except HTTPException:
        return "anonymous"


def auth_summary() -> Tuple[bool, bool]:
    settings = get_settings()
    return bool(settings.AUTH_ENABLED), bool(settings.OIDC_ISSUER)

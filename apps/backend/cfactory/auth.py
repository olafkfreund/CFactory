"""Scoped API-key authentication (#20).

When NO keys are configured, requests are denied unless the local development
opt-in is enabled. As soon as keys ARE configured, requests must present a known
key (via ``Authorization: Bearer <key>`` or ``X-API-Key: <key>``) that carries the
required scope.

This reuses the family's scoped-key idea (AIFactory's ``acw_``-style keys with
``mcp:read``/``mcp:write`` scopes) but keeps it deliberately simple: bare
``read``/``write`` scopes, parsed from a single ``CFACTORY_API_KEYS`` env value.

Seam: the keystore is exposed through the ``keystore_dep`` FastAPI dependency and
the ``get_keystore()`` singleton, mirroring ``store_dep``/``get_store`` etc. Tests
override ``keystore_dep`` (preferred) or call ``set_keys()`` / ``reset_keystore()``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from functools import cache
from typing import Annotated

from fastapi import Depends, Header, HTTPException

from .config import get_settings

# Recognised scopes.
READ = "read"
WRITE = "write"
COCKPIT = "cockpit"

# Audit actor for a caller known ONLY by an API key (#251). A key identifies a
# client, not a person, and every cockpit user shares one — so the honest actor
# says so out loud rather than dressing the client up as an identity. The
# `key-<digest>` suffix keeps two different keys distinguishable in the trail.
UNATTRIBUTED_ACTOR = "unattributed"

logger = logging.getLogger(__name__)

# The credential shapes this fleet issues: CFactory's own `cfk_…` and the
# AIFactory-style `acw_…` (the one #251 was filed about). Anchored and demanding
# real length, so it cannot match the actors the audit seam legitimately produces
# — `system`, `local`, `user:<email>`, `unattributed:key-<digest>` — none of which
# is a bare prefixed token. Widen this if a new key prefix is minted.
#
# Canonical here rather than in audit.py because this is the shape the *issuing*
# boundary enforces; :mod:`cfactory.audit` imports it so redaction and validation
# cannot drift apart.
KEY_SHAPED = re.compile(r"^(?:acw|cfk)_[A-Za-z0-9]{16,}$")


def key_actor(key: str) -> str:
    """Return a stable, non-reversible audit actor for a presented API key.

    NEVER return the key itself: the audit trail is rendered in the cockpit,
    screenshotted, exported and shipped to a SIEM, so a raw key stored as the
    actor hands write access to the fleet to anyone with read access to the
    trail (#251).

    SHA-256 truncated to 12 hex chars — stable across restarts (unlike a random
    id), non-reversible for a high-entropy random key, and long enough that two
    configured keys will not collide. It is a *reference* to a credential, not a
    verifier for one: nothing authenticates against this value.
    """
    return f"{UNATTRIBUTED_ACTOR}:key-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]}"


def secret_matches(candidate: str | None, expected: str | None) -> bool:
    """Constant-time equality for a presented secret vs an expected one.

    The single constant-time comparison helper shared by the API-key keystore
    (auth.py) and the MCP bearer check (mcp.py). Returns False when either side
    is missing. Uses ``hmac.compare_digest`` so the comparison time does not leak
    how many leading characters matched (timing-attack resistant).
    """
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate, expected)


def parse_api_keys(raw: str | None) -> dict[str, set[str]]:
    """Parse the ``CFACTORY_API_KEYS`` string into ``{key: {scopes}}``.

    Format: ``"<key>:read,write;<key2>:read"`` — entries separated by ``;``,
    each entry is ``<key>:<comma-separated-scopes>``. Whitespace is tolerated and
    empty entries are skipped. A key with no scopes after the colon yields an
    empty scope set. The ``cockpit`` scope marks a browser key and does not imply
    either ``read`` or ``write``.
    """
    keys: dict[str, set[str]] = {}
    if not raw:
        return keys
    for raw_entry in raw.split(";"):
        entry = raw_entry.strip()
        if not entry:
            continue
        key, _, scope_part = entry.partition(":")
        key = key.strip()
        if not key:
            continue
        scopes = {s.strip() for s in scope_part.split(",") if s.strip()}
        if not KEY_SHAPED.match(key):
            # ponytail: warn, do not reject. Two ways to "reject" and both are
            # worse than the weak key. Dropping the entry can empty the keystore,
            # silently denying access (or opening it with the dev opt-in).
            # Raising kills the process at settings import, so the cockpit
            # that would let an operator fix the key fails to start.
            logger.warning(
                "CFACTORY_API_KEYS contains a key that is not fleet-shaped "
                "(expected `cfk_`/`acw_` + 16+ alphanumerics): %s. Low-entropy "
                "keys are guessable from the truncated digest published in the "
                "audit trail (#369). Rotate to a generated key.",
                key_actor(key),
            )
        keys[key] = scopes
    return keys


class KeyStore:
    """A set of API keys mapped to the scopes each key holds.

    When empty, the store denies requests unless ``dev_open`` is enabled.
    """

    def __init__(self, keys: dict[str, set[str]] | None = None, dev_open: bool = False):
        self._keys: dict[str, set[str]] = dict(keys or {})
        self.dev_open = dev_open

    def replace(self, keys: dict[str, set[str]] | None = None) -> None:
        """Swap the whole key set in place, keeping this instance's identity.

        Keep ``dev_open`` unchanged while replacing the keys, so this cannot
        leave the store reporting ``configured`` for a different key set.
        """
        self._keys = dict(keys or {})

    @property
    def configured(self) -> bool:
        """True when at least one key is configured (enforcement is ON)."""
        return bool(self._keys)

    @property
    def open(self) -> bool:
        """True when empty and explicitly open for local development."""
        return not self._keys and self.dev_open

    def scopes_for(self, key: str | None) -> set[str] | None:
        """Return the scope set for ``key``, or None if the key is unknown.

        Constant-time: rather than a hashed dict lookup (whose failure time can
        leak how many characters of a candidate key matched), every configured
        key is compared with ``secret_matches`` and the loop never short-circuits
        on the first match — so the comparison cost is independent of which (or
        whether any) key matches. Avoids timing-attack key recovery on the
        keystore that gates the whole /api and /connect surface.
        """
        if key is None:
            return None
        matched: set[str] | None = None
        for known, scopes in self._keys.items():
            if secret_matches(key, known):
                matched = scopes
        return matched

    def preferred_key(self) -> str | None:
        """Return a configured key suitable for handing to a client (#73).

        Prefers a key that carries WRITE (so the editor can act, not just read),
        then one with READ, then any configured key. Returns None when no keys
        are configured; there is no token to hand out.
        """
        if not self._keys:
            return None
        for required in (WRITE, READ):
            for key, scopes in self._keys.items():
                if required in scopes:
                    return key
        # No scoped match — return the first configured key deterministically.
        return next(iter(self._keys))

    def authorize(self, key: str | None, scope: str) -> None:
        """Raise an HTTPException unless ``key`` may exercise ``scope``.

        An empty store allows only with ``dev_open``. Otherwise: 401 for a
        missing/unknown key, 403 when the key lacks the required scope.
        """
        if not self.configured:
            if self.dev_open:
                return
            raise HTTPException(
                status_code=401,
                detail=(
                    "no API keys configured: set CFACTORY_API_KEYS "
                    "(or CFACTORY_API_DEV_OPEN=true for local dev only)"
                ),
                headers={"WWW-Authenticate": "Bearer"},
            )
        scopes = self.scopes_for(key)
        if scopes is None:
            raise HTTPException(
                status_code=401,
                detail="missing or invalid API key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if scope not in scopes:
            raise HTTPException(status_code=403, detail=f"API key lacks required scope: {scope!r}")


@cache
def get_keystore() -> KeyStore:
    """Return the cached process-wide KeyStore, built from settings on first use."""
    settings = get_settings()
    return KeyStore(parse_api_keys(settings.api_keys), dev_open=settings.api_dev_open)


def set_keys(keys: dict[str, set[str]]) -> None:
    """Test helper: replace the cached keystore's keys with ``keys``."""
    get_keystore().replace(keys)


def reset_keystore() -> None:
    """Test helper: drop the cached keystore so it is rebuilt from settings."""
    get_keystore.cache_clear()


def keystore_dep() -> KeyStore:
    """Dependency seam — overridden in tests with a configured KeyStore."""
    return get_keystore()


def extract_key(authorization: str | None, x_api_key: str | None) -> str | None:
    """Pull the API key from an ``Authorization: Bearer`` header or ``X-API-Key``."""
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return token.strip()
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    return None


def authorize_headers(
    keystore: KeyStore,
    authorization: str | None,
    x_api_key: str | None,
    scope: str,
) -> None:
    """Authorize a raw header pair against ``keystore`` for ``scope``.

    Shared by the HTTP key-enforcement middleware and the WebSocket handlers
    (neither can use the ``require_scope`` FastAPI dependency). With an empty
    store, only explicit dev-open mode is a no-op. Raises ``HTTPException``
    (401/403) otherwise — callers translate it into an HTTP response or WS close.
    """
    if keystore.open:
        return
    key = extract_key(authorization, x_api_key)
    keystore.authorize(key, scope)


def require_scope(scope: str):
    """Build a FastAPI dependency that enforces ``scope`` against the keystore.

    In explicit dev-open mode it allows the request and returns None. Otherwise
    it resolves the key from the request headers and authorizes it.
    """

    def dependency(
        keystore: Annotated[KeyStore, Depends(keystore_dep)],
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> str | None:
        if keystore.open:
            return None
        key = extract_key(authorization, x_api_key)
        keystore.authorize(key, scope)
        return key

    return dependency

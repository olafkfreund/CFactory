"""Resolve the authorization mode and project permissions of a card caller."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
from math import inf
from typing import Annotated, Literal, cast

import httpx
from fastapi import Depends, Header, HTTPException

from .api_deps import action_transport_dep, cards_store_dep
from .auth import COCKPIT, KeyStore, extract_key, keystore_dep
from .cards import Card, CardStore
from .config import Settings, get_settings, resolve_tenant, warn_unbound_grants_tenant
from .enterprise import email_from_verified_claims, verified_oidc_claims
from .grants import GrantsUnavailable, Role, fetch_grants

_RANK: dict[Role, int] = {"viewer": 1, "member": 2, "admin": 3}


@dataclass(frozen=True)
class CardAccess:
    mode: Literal["tenant", "grants"] = "tenant"
    roles: Mapping[str, Role] = field(default_factory=dict)
    org_admin: bool = False
    expires: float = inf  # ``Grants.expires``; pushes and consoles check it

    @property
    def restricted(self) -> bool:
        """A grants caller who is not an org admin: reads are filtered by project."""
        return self.mode == "grants" and not self.org_admin

    def can(self, card: Card, min_role: Role) -> bool:
        return self._allows(card.project_id, min_role)

    def project_visible(self, project_id: str | None) -> bool:
        return self._allows(project_id, "viewer")

    def require_project(self, project_id: str | None, min_role: Role) -> None:
        if not self._allows(project_id, min_role):
            raise HTTPException(
                status_code=HTTPStatus.FORBIDDEN, detail="Insufficient project role"
            )

    def require_org_admin(self) -> None:
        if self.mode == "grants" and not self.org_admin:
            raise HTTPException(status_code=HTTPStatus.FORBIDDEN, detail="Org admin required")

    def _allows(self, project_id: str | None, min_role: Role) -> bool:
        if self.mode == "tenant" or self.org_admin:
            return True
        role = self.roles.get(project_id) if project_id is not None else None
        return role is not None and _RANK[role] >= _RANK[min_role]


TENANT_ACCESS = CardAccess()


def grants_on(settings: Settings, keystore: KeyStore, tenant: str) -> bool:
    """True when project grants apply to ``tenant`` (#636): an OIDC issuer, a closed
    keystore and a grants binding. Elsewhere nothing is filtered or refused."""
    return (
        bool(settings.oidc_issuer)
        and not keystore.open
        and settings.grants_binding(tenant) is not None
    )


@dataclass(frozen=True)
class Identity:
    """A caller whose verified token puts them under project grants."""

    tenant: str
    email: str | None
    expires: float  # the token's ``exp``, seconds since the epoch


def identify(  # noqa: PLR0913 — the request's identity headers
    keystore: KeyStore,
    settings: Settings,
    authorization: str | None,
    x_api_key: str | None,
    x_forwarded_id_token: str | None,
    x_tenant_id: str | None,
) -> Identity | None:
    """Who is asking; None for a caller grants do not apply to. A ``cockpit`` key
    without a verified token is a 401."""
    if not settings.oidc_issuer or keystore.open:
        return None
    scopes = keystore.scopes_for(extract_key(authorization, x_api_key)) or set()
    claims = verified_oidc_claims(x_forwarded_id_token, settings)
    if claims is None:
        if COCKPIT in scopes:
            raise HTTPException(
                status_code=HTTPStatus.UNAUTHORIZED,
                detail="Verified ID token required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None
    tenant = resolve_tenant(x_tenant_id, settings)
    if settings.grants_binding(tenant) is None:
        warn_unbound_grants_tenant(tenant)
        return None
    # jwt.decode required and checked ``exp``.
    return Identity(tenant, email_from_verified_claims(claims), float(cast("float", claims["exp"])))


def access_for(
    settings: Settings, identity: Identity, transport: httpx.BaseTransport | None
) -> CardAccess:
    """What ``identity`` may see. Raises :class:`GrantsUnavailable`."""
    if identity.email is None:
        return CardAccess(mode="grants")
    grants = fetch_grants(settings, identity.tenant, identity.email, transport=transport)
    return CardAccess(
        mode="grants", roles=grants.roles, org_admin=grants.org_admin, expires=grants.expires
    )


def card_access_dep(  # noqa: PLR0913 — FastAPI dependency and header declarations
    keystore: Annotated[KeyStore, Depends(keystore_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_forwarded_id_token: str | None = Header(default=None, alias="X-Forwarded-Id-Token"),
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-Id"),
) -> CardAccess:
    settings = get_settings()
    identity = identify(
        keystore, settings, authorization, x_api_key, x_forwarded_id_token, x_tenant_id
    )
    if identity is None:
        return TENANT_ACCESS
    try:
        return access_for(settings, identity, transport)
    except GrantsUnavailable:
        raise HTTPException(
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            detail="Authorization service unavailable",
        ) from None


def org_admin_dep(access: Annotated[CardAccess, Depends(card_access_dep)]) -> None:
    access.require_org_admin()


def authorized_cards_store(
    store: Annotated[CardStore, Depends(cards_store_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> CardStore:
    return store.scoped(store.tenant) if access.mode == "grants" else store

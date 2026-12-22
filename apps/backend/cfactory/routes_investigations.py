"""REST for read-only investigations (#561). Mounted only when the switch is not off."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import investigations
from .access import CardAccess, card_access_dep
from .api_deps import action_transport_dep, audit_dep, cards_store_dep
from .audit import AuditStore
from .auth import KeyStore, keystore_dep, require_scope
from .card_ops import REST_ENDPOINT, AuditContext
from .cards import Card, CardStore
from .config import get_settings
from .enterprise import identity_dep

router = APIRouter(tags=["investigations"])


def _refuse(status: int, reason: str, detail: Any = None) -> HTTPException:
    body = {"reason": reason}
    if detail is not None:
        body["detail"] = detail
    return HTTPException(status_code=status, detail=body)


def _tenancy() -> None:
    if get_settings().multi_tenant:
        raise _refuse(HTTPStatus.CONFLICT, "multi_tenant_unsupported")


def investigation_write(op: str) -> Callable[..., None]:
    """Dependency for a write: write scope, a real key store, single tenant, and
    not draining (``create`` and ``dispatch`` only)."""

    def dependency(
        keystore: Annotated[KeyStore, Depends(keystore_dep)],
        _scope: Annotated[str | None, Depends(require_scope("write"))],
    ) -> None:
        if keystore.open:  # dev-open must never be able to start a run
            raise _refuse(HTTPStatus.FORBIDDEN, "keys_required")
        _tenancy()
        if op in ("create", "dispatch") and get_settings().investigations == "drain":
            raise _refuse(HTTPStatus.SERVICE_UNAVAILABLE, "investigations_draining")

    return dependency


def investigation_read(_scope: Annotated[str | None, Depends(require_scope("read"))]) -> None:
    _tenancy()


class CreateInvestigationCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: str = Field(min_length=1, max_length=investigations.REQUEST_MAX)
    repository_id: int


class DispatchInvestigation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: str
    sha: str
    test_command: str | None
    limits: dict[str, Any] | None = None


@router.get("/api/investigations/context", dependencies=[Depends(investigation_read)])
def investigation_context(  # noqa: PLR0913 — FastAPI dependencies
    store: Annotated[CardStore, Depends(cards_store_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    repository_id: int | None = None,
) -> dict[str, object]:
    try:
        return investigations.context(
            store,
            get_settings(),
            repository_id,
            AuditContext(audit, actor, endpoint=REST_ENDPOINT),
            transport,
            access=access,
        )
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason) from None


@router.post("/api/investigations/cards", dependencies=[Depends(investigation_write("create"))])
def create_investigation_card(  # noqa: PLR0913 — FastAPI dependencies
    body: CreateInvestigationCard,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> Card:
    try:
        return investigations.create_card(
            store,
            AuditContext(audit, actor, endpoint=REST_ENDPOINT),
            get_settings(),
            body.request,
            body.repository_id,
            transport,
            access=access,
        )
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason) from None


@router.post(
    "/api/cards/{key}/actions/investigate", dependencies=[Depends(investigation_write("dispatch"))]
)
def dispatch_investigation(  # noqa: PLR0913 — FastAPI dependencies
    key: str,
    body: DispatchInvestigation,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, str]:
    try:
        return investigations.dispatch(
            store,
            AuditContext(audit, actor),
            get_settings(),
            key,
            body.request,
            body.sha,
            body.test_command,
            body.limits,
            transport,
            access=access,
        )
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason, exc.detail) from None


@router.get("/api/cards/{key}/investigate", dependencies=[Depends(investigation_read)])
def recover_investigation(
    key: str,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, Any]:
    try:
        return investigations.recover(store, key, access=access)
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason) from None


@router.get("/api/cards/{key}/investigate/{run_id}", dependencies=[Depends(investigation_read)])
def get_investigation(
    key: str,
    run_id: str,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, Any]:
    try:
        return investigations.get_run(store, get_settings(), key, run_id, transport, access=access)
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason, exc.detail) from None


@router.get(
    "/api/cards/{key}/investigate/{run_id}/logs", dependencies=[Depends(investigation_read)]
)
def investigation_logs(  # noqa: PLR0913 — FastAPI dependencies
    key: str,
    run_id: str,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
    after: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    if after < 0 or not 1 <= limit <= 500:  # noqa: PLR2004 — upstream limit
        raise _refuse(422, "invalid_cursor")
    try:
        return investigations.logs(
            store, get_settings(), key, run_id, after, limit, transport, access=access
        )
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason, exc.detail) from None


@router.post(
    "/api/cards/{key}/investigate/{run_id}/lease",
    dependencies=[Depends(investigation_write("lease"))],
)
def lease_investigation(  # noqa: PLR0913 — FastAPI dependencies
    key: str,
    run_id: str,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, Any]:
    try:
        return investigations.lease(
            store, AuditContext(audit, actor), get_settings(), key, run_id, transport, access=access
        )
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason, exc.detail) from None


@router.post(
    "/api/cards/{key}/investigate/{run_id}/stop",
    dependencies=[Depends(investigation_write("stop"))],
)
def stop_investigation(  # noqa: PLR0913 — FastAPI dependencies
    key: str,
    run_id: str,
    store: Annotated[CardStore, Depends(cards_store_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    actor: Annotated[str, Depends(identity_dep)],
    access: Annotated[CardAccess, Depends(card_access_dep)],
) -> dict[str, Any]:
    try:
        return investigations.stop(
            store, AuditContext(audit, actor), get_settings(), key, run_id, transport, access=access
        )
    except investigations.InvestigationError as exc:
        raise _refuse(exc.status, exc.reason, exc.detail) from None

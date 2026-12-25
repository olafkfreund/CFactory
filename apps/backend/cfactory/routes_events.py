"""Inbound event ingress + poll-and-hydrate refresh.

Both endpoints broadcast WorkItem updates to connected cockpits via the shared
WebSocket manager.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from . import card_ops
from .access import CardAccess, grants_on
from .adapters import AdapterError, BaseHTTPAdapter, hydrate, live_ids_all_orgs
from .api_deps import (
    action_transport_dep,
    adapters_dep,
    audit_dep,
    cards_store_dep,
    deployment_admin_dep,
    store_dep,
)
from .audit import AuditStore
from .auth import COCKPIT, KeyStore, extract_key, keystore_dep
from .card_intake import apply_status
from .card_scope import foreign_to_default
from .cards import CardStore
from .config import get_settings, resolve_tenant
from .error_ref import error_reference
from .models import CompletionEvent
from .store import WorkItemStore
from .visibility import visible_access_dep
from .ws import get_manager

logger = logging.getLogger(__name__)

router = APIRouter(tags=["events"])


@router.post("/api/events")
@router.post("/api/events/completion")
async def ingest_event(  # noqa: PLR0913 — FastAPI dependency and header declarations
    event: CompletionEvent,
    request: Request,
    store: Annotated[WorkItemStore, Depends(store_dep)],
    cards: Annotated[CardStore, Depends(cards_store_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    keystore: Annotated[KeyStore, Depends(keystore_dep)],
) -> dict[str, str]:
    """Ingest an RFC-0001 completion event. Idempotent by the CloudEvents
    ``id`` (#471 cutover): a re-delivery of the same ``id`` is accepted but is
    a no-op (no timeline append, no re-broadcast), while a legitimate re-run
    carries a new ``id`` and is recorded. Both ``/api/events`` and the
    RFC-documented ``/api/events/completion`` resolve here.

    A TFactory result older (by event time) than one already recorded for the
    same task is kept in the timeline, changes nothing else and also answers
    ``duplicate`` (TFactory#1718). An event sent without a time is never late and
    never makes another one late.

    An applied event is also written back onto the planning card joined to this
    correlation, if there is one (RFC-0019 §3.2) — the board is the live view of
    the same stream, not a second copy of it. That write-back is also where an
    explicitly-driven sequence advances (RFC-0020 §3.7): the stage that just
    finished is settled and the next queued one dispatched, which is why the
    transport and the audit chain are threaded in here rather than a second
    orchestrator existing to do it."""
    key = extract_key(request.headers.get("authorization"), request.headers.get("x-api-key"))
    browser_key = COCKPIT in (keystore.scopes_for(key) or set())
    settings = get_settings()
    tenant = resolve_tenant(request.headers.get("x-tenant-id"), settings)
    if browser_key and grants_on(settings, keystore, tenant):
        raise HTTPException(status_code=403, detail="Factory key required")
    # #636: only a factory key's report says which project the work is in.
    unauthenticated = getattr(request.state, "unauthenticated_event", False)
    # #661: a new row decides who owns the key, so only a factory key may create one.
    if (
        settings.multi_tenant
        and (browser_key or unauthenticated)
        and await run_in_threadpool(store.version, event.correlation_key) is None
    ):
        raise HTTPException(status_code=403, detail="Factory key required")
    # #710: no X-Tenant-Id is ``default`` by fallback, not by claim.
    if (
        settings.multi_tenant
        and not (request.headers.get("x-tenant-id") or "").strip()
        and await run_in_threadpool(foreign_to_default, store.unscoped(), cards, event)
    ):
        raise HTTPException(
            status_code=409, detail="Another tenant has this correlation key; send X-Tenant-Id"
        )
    upsert = partial(
        store.upsert_from_event,
        event,
        trusted=not (browser_key or keystore.open or unauthenticated),
    )
    work_item, applied = await run_in_threadpool(upsert)
    if applied:
        ctx = card_ops.AuditContext(audit, card_ops.SEQUENCE_ACTOR, endpoint="/api/events")
        write_card = partial(
            apply_status,
            cards,
            event=event,
            transport=transport,
            on_dispatch=card_ops.dispatch_recorder(ctx),
        )
        work_item = await run_in_threadpool(store.apply_latest, work_item, write_card)
        manager = get_manager()
        await manager.broadcast_item(
            store,
            work_item.correlation_key,
            {"type": "workitem", "item": work_item.model_dump(mode="json")},
            settings.multi_tenant,
        )
    return {
        "status": "accepted" if applied else "duplicate",
        "correlation_key": event.correlation_key,
    }


@router.post("/api/refresh")
async def refresh(
    store: Annotated[WorkItemStore, Depends(store_dep)],
    access: Annotated[CardAccess, Depends(visible_access_dep)],
    adapters: Annotated[list[BaseHTTPAdapter], Depends(adapters_dep)],
    deployment_admin: Annotated[bool, Depends(deployment_admin_dep)],
) -> dict[str, object]:
    """Poll every upstream service and hydrate the store. Best-effort:
    an unreachable service is reported, not fatal."""
    result: dict[str, object] = {}
    # The adapters list the deployment's keys, not the caller's tenant: write like
    # the poll loop (unscoped) instead of filing them under the caller (#521).
    db = store.unscoped()
    for adapter in adapters:
        try:
            items = await run_in_threadpool(adapter.list_items)
            hydrated = await run_in_threadpool(hydrate, db, items)
            # Reconcile: drop stale non-terminal stages the upstream no longer
            # reports, so finished/removed tasks stop showing as "running".
            # Factory#3702/#517: list the extra org keys too; None = one failed, skip.
            live_ids = await run_in_threadpool(
                live_ids_all_orgs,
                adapter,
                items,
                get_settings().extra_tokens_for(adapter.service.value),
            )
            cleared = 0
            if live_ids is not None:
                cleared = await run_in_threadpool(db.reconcile_snapshot, adapter.service, live_ids)
            result[adapter.service.value] = (
                {"hydrated": hydrated, "cleared": cleared} if cleared else hydrated
            )
        except AdapterError as exc:
            # AdapterError looks repo-owned and safe, but base.py builds it as
            # f"{service}: GET {path} failed: {exc}" around the inner httpx
            # error -- so it launders the upstream host and URL through a
            # friendly-looking type.
            ref = error_reference(
                logger, f"adapter hydrate failed for {adapter.service.value}", exc
            )
            result[adapter.service.value] = {"error": f"the provider call failed (reference {ref})"}
        finally:
            adapter.close()
    await get_manager().broadcast_snapshot(store, get_settings().multi_tenant)
    # The per-service counts describe items a restricted caller may not see (#636),
    # and they cover every tenant (#679).
    return {"refreshed": {} if access.restricted or not deployment_admin else result}

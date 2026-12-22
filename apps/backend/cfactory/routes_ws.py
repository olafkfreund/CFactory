"""The cockpit live-feed WebSocket: pushes the current snapshot on connect, then
keeps the socket open for broadcast pushes from the shared manager.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from .api_deps import action_transport_dep, cards_store_dep, reject_unauthorized_ws, store_dep
from .auth import KeyStore, keystore_dep
from .cards import CardStore
from .config import get_settings, resolve_tenant
from .store import WorkItemStore
from .visibility import authorize_socket
from .ws import get_manager

router = APIRouter(tags=["ws"])


@router.websocket("/api/ws")
async def cockpit_feed(
    websocket: WebSocket,
    store: Annotated[WorkItemStore, Depends(store_dep)],
    cards: Annotated[CardStore, Depends(cards_store_dep)],
    keystore: Annotated[KeyStore, Depends(keystore_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
) -> None:
    if await reject_unauthorized_ws(websocket):
        return
    rejected, viewer = await authorize_socket(
        websocket, store=store, cards=cards, keystore=keystore, transport=transport
    )
    if rejected:
        return
    manager = get_manager()
    settings = get_settings()
    tenant = (
        resolve_tenant(websocket.headers.get("x-tenant-id"), settings)
        if settings.multi_tenant
        else None
    )
    await manager.connect(websocket, tenant, viewer)

    async def drain() -> None:
        while True:
            # Client sends periodic "ping" keepalives; we only need to drain
            # them. receive_text raises WebSocketDisconnect when it goes away.
            await websocket.receive_text()

    try:
        # Push the current state immediately so a fresh or *reconnecting*
        # client is up to date at once, rather than waiting for the next
        # poll-loop broadcast (which is what made reconnects look stale).
        # A filtered client's snapshot is rebuilt from its own store: hand it none.
        items = [] if viewer is not None else await run_in_threadpool(store.list)
        await manager.send(
            websocket,
            {"type": "snapshot", "items": [wi.model_dump(mode="json") for wi in items]},
        )
        if viewer is None:
            await drain()
        else:
            # The socket lasts no longer than the token that identified it.
            try:
                await asyncio.wait_for(drain(), max(viewer.seconds_left(), 0))
            except TimeoutError:
                await websocket.close(code=1008)
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)

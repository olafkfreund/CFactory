"""WebSocket broadcast hub — pushes WorkItem updates to connected cockpits (#10)."""

from __future__ import annotations

import time
from functools import cache
from typing import Any, Protocol

from fastapi import WebSocket
from starlette.concurrency import run_in_threadpool

# How long one batch's filtering decision is used before a viewer is judged again.
# shortcut: a batch slower than this filters each viewer again, one at a time;
# batch the second pass if large boards make that slow.
_DECISION_SECONDS = 1.0


class Viewer(Protocol):
    """A filtered client (:class:`cfactory.visibility.Viewer`). Declared here so
    the hub never imports the filter, which sits above it."""

    @property
    def expired(self) -> bool: ...

    async def filter_batch(
        self, viewers: list[Any], message: dict[str, Any], progress: Any
    ) -> list[tuple[dict[str, Any], float] | None]:
        """What each viewer may see, and until when (monotonic seconds)."""


class ConnectionManager:
    """Tracks connected cockpit clients and fans out JSON messages to them."""

    def __init__(self) -> None:
        self._active: dict[WebSocket, str | None] = {}
        # #636: the clients whose pushes are filtered by project grants.
        self._viewers: dict[WebSocket, Viewer] = {}

    async def connect(
        self, websocket: WebSocket, tenant: str | None = None, viewer: Viewer | None = None
    ) -> None:
        await websocket.accept()
        self._active[websocket] = tenant
        if viewer is not None:
            self._viewers[websocket] = viewer

    def disconnect(self, websocket: WebSocket) -> None:
        self._active.pop(websocket, None)
        self._viewers.pop(websocket, None)

    @property
    def count(self) -> int:
        return len(self._active)

    async def send(self, websocket: WebSocket, message: dict[str, Any]) -> None:
        """Send one client ``message``, filtered as a broadcast to it would be."""
        await self._deliver([websocket], message, None)

    async def broadcast(
        self,
        message: dict[str, Any],
        tenant: str | None = None,
        progress: Any = None,
    ) -> None:
        """Fan out to every client, or only to clients of ``tenant`` when it is set.

        ``progress`` is the record behind a progress message: filtered clients are
        judged by it.
        """
        targets = [
            ws
            for ws, ws_tenant in list(self._active.items())
            if tenant is None or ws_tenant == tenant
        ]
        await self._deliver(targets, message, progress)

    async def broadcast_item(
        self,
        store: Any,
        correlation_key: str,
        message: dict[str, Any],
        multi_tenant: bool,
        progress: Any = None,
    ) -> None:
        """Push about one work item: to every client, or with multi-tenant on only
        to each tenant that has a row for it, with that row (#710). No row, no push. A
        progress record is judged as ``GET /api/progress`` judges it (#661)."""
        if not multi_tenant:
            await self.broadcast(message, progress=progress)
            return
        tenants = set(self._active.values()) - {None}
        if progress is None and store.tenant is not None:
            tenants &= {store.tenant}  # a scoped writer wrote that tenant's row only
        for tenant in tenants:
            view = store.scoped(tenant)
            if progress is None:
                # Another tenant may hold the same key: never forward its item.
                wi = await run_in_threadpool(view.get, correlation_key)
                if wi is not None:
                    own = {**message, "item": wi.model_dump(mode="json")}
                    await self.broadcast(own, tenant=tenant)
            elif await run_in_threadpool(progress.visible_in, view):
                await self.broadcast(message, tenant=tenant, progress=progress)

    async def _deliver(
        self,
        targets: list[WebSocket],
        message: dict[str, Any],
        progress: Any,
    ) -> None:
        # Split before any await, so a client leaving mid-push stays filtered.
        plain = [ws for ws in targets if ws not in self._viewers]
        filtered = {ws: self._viewers[ws] for ws in targets if ws in self._viewers}
        for ws in plain:
            await self._send_one(ws, message)
        if not filtered:
            return
        viewers = list(filtered.values())
        # Taken before filtering: a stall inside it must count against the decision.
        decided = time.monotonic()
        payloads = await viewers[0].filter_batch(viewers, message, progress)
        for (ws, viewer), batched in zip(filtered.items(), payloads, strict=True):
            # An earlier, slow send can also outlast a role: judge this viewer again.
            decision = batched
            if time.monotonic() - decided > _DECISION_SECONDS:
                decision = (await viewer.filter_batch([viewer], message, progress))[0]
            # One that outlived its grants (cached ones can) is made once more.
            if decision is not None and time.monotonic() >= decision[1]:
                decision = (await viewer.filter_batch([viewer], message, progress))[0]
            # Rechecked per send: the grants limit (#665), and the token, which an
            # earlier, slow send can outlast.
            if decision is not None and time.monotonic() < decision[1] and not viewer.expired:
                await self._send_one(ws, decision[0])

    async def _send_one(self, websocket: WebSocket, message: dict[str, Any]) -> None:
        try:
            await websocket.send_json(message)
        except Exception:  # noqa: BLE001 — a broken client must not break the fan-out
            self.disconnect(websocket)

    async def broadcast_snapshot(self, store: Any, multi_tenant: bool) -> None:
        """Push the board: one unscoped list, or one list per connected tenant (#521).

        ``store.scoped`` re-scopes any store, so an already-scoped request store works.
        """
        if not multi_tenant:
            items = await run_in_threadpool(store.list)
            await self.broadcast(
                {"type": "snapshot", "items": [wi.model_dump(mode="json") for wi in items]}
            )
            return
        for tenant in set(self._active.values()):
            items = await run_in_threadpool(store.scoped(tenant).list)
            await self.broadcast(
                {"type": "snapshot", "items": [wi.model_dump(mode="json") for wi in items]},
                tenant=tenant,
            )


@cache
def get_manager() -> ConnectionManager:
    return ConnectionManager()

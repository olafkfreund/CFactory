"""Live agent console proxy — server-side rmux WS re-stream (#34).

The cockpit connects to ``WS /api/live-agents/{correlation_key}/ws`` on *this*
backend. We resolve the correlation key to an AIFactory ``spec_id``, open the
upstream rmux console WebSocket
(``ws(s)://aifactory/api/tasks/{spec_id}/agent-console/ws``) server-side, and
pump its ANSI pane bytes down to the cockpit. The browser never learns the
AIFactory URL and never holds an AIFactory token — both stay in this process.

**Read-only by design:** we never POST ``/attach`` and never forward cockpit
keystrokes upstream. Frames from the cockpit are drained solely to detect
disconnect. The upstream's initial ``{"type":"connected"}`` control frame is
swallowed so only terminal output reaches xterm.js.

Best-effort: an unknown key, an rmux-off upstream, or a dropped upstream closes
the cockpit socket cleanly rather than raising.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote

import websockets
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .adapters.aifactory import AIFactoryAdapter
from .adapters.base import AdapterError, AdapterItem
from .config import Settings

log = logging.getLogger("cfactory.live_agent_proxy")

# WebSocket close codes (4000-4999 are application-defined).
WS_NO_AGENT = 4404  # no live agent for this correlation key
WS_UPSTREAM_DOWN = 1011  # upstream console unreachable / errored
WS_POLICY = 1008  # the viewer's token ran out

# Injectable so tests can supply a fake upstream instead of a real socket.
ConnectFn = Callable[..., Any]
# "May this viewer still watch?" (#636), asked before each frame.
Permitted = Callable[[], Awaitable[float | None]]


def resolve_task(
    adapter: AIFactoryAdapter,
    correlation_key: str,
    owned: Callable[[str], bool] | None = None,
) -> AdapterItem | None:
    """The AIFactory task list row for a cockpit correlation key.

    The cockpit keys agents by correlation key (often a GitHub issue number); the
    upstream console is addressed by ``spec_id`` (the task id). We look it up in
    the same ``/api/tasks`` list discovery uses. Returns ``None`` if not found.
    ``owned(spec_id)`` skips tasks of another tenant that has the same key (#710).
    """
    for item in adapter.list_items():
        if item.correlation_key == correlation_key and (owned is None or owned(item.task_id)):
            return item
    return None


def resolve_spec_id(adapter: AIFactoryAdapter, correlation_key: str) -> str | None:
    """Map a cockpit correlation key back to the AIFactory ``spec_id``."""
    item = resolve_task(adapter, correlation_key)
    return None if item is None else item.task_id


def upstream_ws_url(settings: Settings, spec_id: str) -> str:
    """ws(s):// URL of the AIFactory agent console for ``spec_id``."""
    base = (
        settings.aifactory_api_url.replace("https://", "wss://")
        .replace("http://", "ws://")
        .rstrip("/")
    )
    return f"{base}/api/tasks/{quote(spec_id, safe='')}/agent-console/ws"


def _auth_headers(settings: Settings) -> dict[str, str]:
    token = settings.token_for("aifactory")
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def is_control_frame(raw: str | bytes) -> bool:
    """True for the upstream's JSON connection-control frame (not terminal data).

    Pane output arrives as binary; the only text JSON frame is the initial
    ``{"type":"connected","connection_id":...}`` handshake, which xterm must not
    render.
    """
    if isinstance(raw, (bytes, bytearray)):
        return False
    try:
        data: Any = json.loads(raw)
    except (ValueError, TypeError):
        return False
    return isinstance(data, dict) and data.get("type") == "connected"


def _expired(expires: float | None) -> bool:
    return expires is not None and time.time() >= expires


async def _still_permitted(permitted: Permitted) -> bool:
    """Whether a frame may go now; an answer that ran out on the way back is asked once more."""
    for _ in range(2):
        limit = await permitted()
        if limit is None:
            return False
        if time.monotonic() < limit:
            return True
    return False


async def _pump_upstream_to_cockpit(
    cockpit: WebSocket, upstream: Any, permitted: Permitted | None, expires: float | None
) -> None:
    """Forward upstream pane frames to the cockpit, dropping control frames."""
    async for raw in upstream:
        if is_control_frame(raw):
            continue
        if permitted is not None and not await _still_permitted(permitted):
            await _close(cockpit, WS_NO_AGENT, "no live agent for key")
            return
        if _expired(expires):  # checked last: the check above can take a while
            await _close(cockpit, WS_POLICY, "token expired")
            return
        if isinstance(raw, (bytes, bytearray)):
            await cockpit.send_bytes(bytes(raw))
        else:
            await cockpit.send_text(raw)


async def _drain_cockpit(cockpit: WebSocket) -> None:
    """Read-only: consume (and discard) cockpit frames to detect disconnect."""
    try:
        while True:
            await cockpit.receive()
    except WebSocketDisconnect:
        return


async def proxy_agent_console(  # noqa: PLR0913 — flat params for the one proxy entry point
    cockpit: WebSocket,
    correlation_key: str,
    adapter: AIFactoryAdapter,
    settings: Settings,
    *,
    connect: ConnectFn = websockets.connect,
    allowed: Callable[[str, str | None], float | None] | None = None,
    expires: float | None = None,
    owned: Callable[[str], bool] | None = None,
) -> None:
    """Accept the cockpit socket and bridge it to the upstream rmux console.

    ``allowed(spec_id, repo)`` gates a grants viewer (#636): asked before connecting
    and before each frame. A refusal looks like no agent at all. ``expires`` (epoch
    seconds) is the viewer's token deadline, for setup and delivery alike.
    ``owned(spec_id)`` says whether the task is the caller's tenant's (#710).
    """
    await cockpit.accept()

    if not adapter.rmux_enabled():
        await _close(cockpit, WS_NO_AGENT, "live agents disabled upstream")
        return
    try:
        item = await run_in_threadpool(resolve_task, adapter, correlation_key, owned)
    except AdapterError:
        item = None
    permitted: Permitted | None = None
    if allowed is not None and item is not None:

        async def permitted() -> float | None:
            return await run_in_threadpool(allowed, item.task_id, item.repo)

    if item is None or (permitted is not None and not await _still_permitted(permitted)):
        await _close(cockpit, WS_NO_AGENT, "no live agent for key")
        return
    if _expired(expires):
        await _close(cockpit, WS_POLICY, "token expired")
        return
    spec_id = item.task_id

    url = upstream_ws_url(settings, spec_id)
    try:
        async with connect(url, additional_headers=_auth_headers(settings)) as upstream:
            await _bridge(cockpit, upstream, permitted, expires)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — upstream down/closed is expected, not fatal
        log.debug("live-agent upstream %s failed: %s", url, exc)
        await _close(cockpit, WS_UPSTREAM_DOWN, "upstream console closed")


async def _bridge(
    cockpit: WebSocket,
    upstream: Any,
    permitted: Permitted | None = None,
    expires: float | None = None,
) -> None:
    """Run both directions until either side ends or the token does, then tear down."""
    up = asyncio.create_task(_pump_upstream_to_cockpit(cockpit, upstream, permitted, expires))
    down = asyncio.create_task(_drain_cockpit(cockpit))
    try:
        done, _ = await asyncio.wait(
            {up, down},
            timeout=None if expires is None else max(expires - time.time(), 0),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done:
            await _close(cockpit, WS_POLICY, "token expired")
    finally:
        for task in (up, down):
            if not task.done():
                task.cancel()
        await asyncio.gather(up, down, return_exceptions=True)
        await _close(cockpit, 1000, "session ended")


async def _close(cockpit: WebSocket, code: int, reason: str) -> None:
    """Close the cockpit socket if still open (idempotent)."""
    if cockpit.application_state is not WebSocketState.DISCONNECTED:
        # RuntimeError here just means it is already closing/closed.
        with contextlib.suppress(RuntimeError):
            await cockpit.close(code=code, reason=reason)

"""Live AIFactory agent discovery + the read-only rmux console WS proxy."""

from __future__ import annotations

from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, WebSocket
from starlette.concurrency import run_in_threadpool

from .access import CardAccess
from .adapters import AIFactoryAdapter, BaseHTTPAdapter
from .api_deps import (
    action_transport_dep,
    adapters_dep,
    cards_store_dep,
    live_agent_connect_dep,
    reject_unauthorized_ws,
    store_dep,
)
from .auth import KeyStore, keystore_dep
from .cards import CardStore
from .config import get_settings
from .live_agent_proxy import ConnectFn, proxy_agent_console
from .live_agents import (
    LiveAgent,
    LiveAgentsResult,
    discover_live_agents,
    discover_tfactory_agents,
)
from .models import Service
from .store import Reports, WorkItemStore, writer_id
from .visibility import (
    ConsoleGate,
    authorize_socket,
    visible_access_dep,
    visible_store_dep,
    with_report,
)

router = APIRouter(tags=["live-agents"])


def _agent_visible(store: WorkItemStore, reports: Reports, agent: LiveAgent) -> bool:
    """An agent shows only when its own task wrote the visible row, and the row
    stays visible with what the task reports now (#636)."""
    writer = writer_id(agent.service.value, agent.spec_id)
    return writer in reports and store.allows(with_report(reports, writer, agent.repo))


@router.get("/api/live-agents")
async def get_live_agents(
    # Ahead of the adapters, so a refused caller opens no upstream client.
    access: Annotated[CardAccess, Depends(visible_access_dep)],
    store: Annotated[WorkItemStore, Depends(visible_store_dep)],
    adapters: Annotated[list[BaseHTTPAdapter], Depends(adapters_dep)],
) -> dict[str, object]:
    """Currently-active AIFactory agent sessions the cockpit can stream (#33).

    Read-only and best-effort: returns ``rmux_enabled=false`` (and no agents)
    when AIFactory's rmux console is off or the service is unreachable. Each
    agent carries a cockpit-side ``ws_path`` that the backend WS proxy (#34)
    re-streams from — the browser never sees an AIFactory URL or token."""
    ai = next((a for a in adapters if a.service is Service.AIFACTORY), None)
    tf = next((a for a in adapters if a.service is Service.TFACTORY), None)
    try:
        if isinstance(ai, AIFactoryAdapter):
            result = await run_in_threadpool(discover_live_agents, ai)
        else:
            result = LiveAgentsResult(rmux_enabled=False, agents=[])
        # #184: also surface TFactory's active verify sessions as non-streamable
        # rows so the panel isn't falsely idle during test-stage agent work.
        if tf is not None:
            tf_agents = await run_in_threadpool(discover_tfactory_agents, tf)
            result = LiveAgentsResult(
                rmux_enabled=result.rmux_enabled, agents=[*result.agents, *tf_agents]
            )
    finally:
        for adapter in adapters:
            adapter.close()
    agents = result.agents
    multi_tenant = get_settings().multi_tenant
    if multi_tenant or access.restricted:
        rows = await run_in_threadpool(store.reports, [a.correlation_key for a in agents])
        if multi_tenant:  # #661/#710: each upstream task is one tenant's
            mine = await run_in_threadpool(
                store.listed, [(a.correlation_key, a.service, a.spec_id) for a in agents]
            )
            agents = [a for a in agents if (a.correlation_key, a.service, a.spec_id) in mine]
        if access.restricted:
            agents = [
                a for a in agents if _agent_visible(store, rows.get(a.correlation_key, {}), a)
            ]
    return {
        "rmux_enabled": result.rmux_enabled,
        "count": len(agents),
        "agents": [a.model_dump(mode="json") for a in agents],
    }


@router.websocket("/api/live-agents/{correlation_key:path}/ws")
async def live_agent_ws(  # noqa: PLR0913 — FastAPI dependency declarations
    websocket: WebSocket,
    correlation_key: str,
    adapters: Annotated[list[BaseHTTPAdapter], Depends(adapters_dep)],
    connect: Annotated[ConnectFn, Depends(live_agent_connect_dep)],
    store: Annotated[WorkItemStore, Depends(store_dep)],
    cards: Annotated[CardStore, Depends(cards_store_dep)],
    keystore: Annotated[KeyStore, Depends(keystore_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
) -> None:
    """Stream one AIFactory agent's rmux console to the cockpit (#34).

    Read-only server-side proxy: resolves the correlation key to a spec_id,
    opens AIFactory's agent-console WS, and pumps ANSI bytes down. The
    AIFactory URL and token never leave this process."""
    if await reject_unauthorized_ws(websocket):
        return
    ai = next((a for a in adapters if isinstance(a, AIFactoryAdapter)), None)
    try:
        rejected, viewer = await authorize_socket(
            websocket, store=store, cards=cards, keystore=keystore, transport=transport
        )
        if rejected:
            return
        if ai is None:
            await websocket.accept()
            await websocket.close(code=4404, reason="aifactory adapter unavailable")
            return
        settings = get_settings()

        def owned(spec_id: str) -> bool:
            # #661/#710: another tenant's task looks like no agent at all.
            return bool(store.listed([(correlation_key, Service.AIFACTORY, spec_id)]))

        gate = None if viewer is None else ConsoleGate(viewer, correlation_key)
        await proxy_agent_console(
            websocket,
            correlation_key,
            ai,
            settings,
            connect=connect,
            allowed=None if gate is None else gate.allowed,
            expires=None if viewer is None else viewer.identity.expires,
            owned=owned if settings.multi_tenant else None,
        )
    finally:
        for adapter in adapters:
            adapter.close()

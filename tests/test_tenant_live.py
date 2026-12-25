"""Two tenants, one test per path that pushes or reads live state (#661)."""

# ruff: noqa: ARG001 - fixtures are requested for their setup

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from cfactory import api_deps, config, mcp, progress, upstream_ws
from cfactory.adapters import AIFactoryAdapter
from cfactory.app import adapters_dep, copilot_dep, create_app, live_agent_connect_dep
from cfactory.auth import get_keystore, set_keys
from cfactory.cards import CardStore
from cfactory.copilot import Copilot
from cfactory.models import CompletionEvent, Service
from cfactory.progress import LiveProgress, LiveProgressHub
from cfactory.store import WorkItemStore
from cfactory.ws import get_manager
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

_NOW = datetime(2026, 12, 23, tzinfo=UTC)


def _event(key, event_id, status="planned"):
    return CompletionEvent(
        id=event_id,
        correlation_key=key,
        service=Service.PFACTORY,
        task_id=f"t-{key}",
        status=status,
        phase="pfactory",
        updated_at=_NOW,
    )


def _progress(key):
    return LiveProgress(correlation_key=key, service=Service.PFACTORY, updated_at=_NOW)


def _recorded(items, key):
    """As the poll loop fills it: the row it was recorded on, and by whom."""
    record = _progress(key)
    seen = items.version(key)
    if seen:
        record.row, record.writer = seen[0], f"pfactory:t-{key}"
    return record


class _WS:
    def __init__(self):
        self.sent = []

    async def accept(self):
        pass

    async def send_json(self, message):
        self.sent.append(message)

    def keys(self, kind):
        return [m["item"]["correlation_key"] for m in self.sent if m["type"] == kind]


@pytest.fixture(params=[True, False], ids=["multi", "single"])
def multi(request, monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", str(request.param).lower())
    config.reset_settings()
    get_manager.cache_clear()
    yield request.param
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()
    get_manager.cache_clear()


@pytest.fixture
def items(multi, tmp_path, monkeypatch):
    """``ka`` is tenant a's, ``kb`` tenant b's."""
    store = WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")
    for tenant in ("a", "b"):
        key = f"k{tenant}"
        store.scoped(tenant).upsert_from_event(_event(key, f"e-{key}"))
        ran = {"service": Service.AIFACTORY, "task_id": f"spec-{key}"}  # #710: whose agent
        store.scoped(tenant).upsert_from_event(_event(key, f"a-{key}").model_copy(update=ran))
    for module in (api_deps, mcp, progress):
        monkeypatch.setattr(module, "get_store", lambda: store)
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    for module in (api_deps, upstream_ws):
        monkeypatch.setattr(module, "get_cards_store", lambda: cards)
    return store


def _sockets(multi):
    a, b = _WS(), _WS()

    async def connect():
        await get_manager().connect(a, "a" if multi else None)
        await get_manager().connect(b, "b" if multi else None)

    asyncio.run(connect())
    return a, b


def test_event_push(multi, items):
    a, b = _sockets(multi)
    body = _event("ka", "e2", "approved").model_dump(mode="json")
    resp = TestClient(create_app()).post("/api/events", json=body, headers={"X-Tenant-Id": "a"})
    assert resp.status_code == 200, resp.text
    assert a.keys("workitem") == ["ka"]
    assert b.keys("workitem") == ([] if multi else ["ka"])


def test_unbound_upstream_push(multi, items):
    a, b = _sockets(multi)
    raw = json.dumps(_event("kb", "e3", "approved").model_dump(mode="json"))
    asyncio.run(upstream_ws.handle_message(Service.PFACTORY, raw, items, get_manager()))
    # #709: the socket is the default tenant's, so b's row is not written or pushed.
    assert a.keys("workitem") == ([] if multi else ["kb"])
    assert b.keys("workitem") == ([] if multi else ["kb"])


def test_unbound_push_reaches_the_default_tenant(multi, items):
    mine, other = _WS(), _WS()

    async def connect():
        await get_manager().connect(mine, "default" if multi else None)
        await get_manager().connect(other, "a" if multi else None)

    asyncio.run(connect())
    raw = json.dumps(_event("new", "e4", "approved").model_dump(mode="json"))
    asyncio.run(upstream_ws.handle_message(Service.PFACTORY, raw, items, get_manager()))
    assert mine.keys("workitem") == ["new"]
    assert other.keys("workitem") == ([] if multi else ["new"])


def test_poll_loop_progress_push(multi, items, monkeypatch):
    a, b = _sockets(multi)
    # "moved" was recorded on b's row, which is then deleted and created by a.
    items.scoped("b").upsert_from_event(_event("moved", "e5"))
    moved = _recorded(items, "moved")
    items.delete("moved")
    items.scoped("a").upsert_from_event(_event("moved", "e6"))
    batch = [_recorded(items, "ka"), _recorded(items, "kb"), _progress("no-row"), moved]
    nobody = _WS()  # no tenant: with the flag on it must get nothing
    asyncio.run(get_manager().connect(nobody, None))
    monkeypatch.setattr(progress, "poll_progress_once", lambda *_a: batch)

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(progress.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(progress._poll_loop(LiveProgressHub(), get_manager(), config.get_settings(), 0))
    if multi:
        assert (a.keys("progress"), b.keys("progress")) == (["ka"], ["kb"])
        assert nobody.keys("progress") == []
    else:
        assert a.keys("progress") == b.keys("progress") == ["ka", "kb", "no-row", "moved"]


def test_progress_list(multi, items):
    hub = progress.get_progress_hub()
    for key in ("ka", "kb", "no-row"):
        hub.update(_recorded(items, key))
    client = TestClient(create_app())

    def listed(tenant):
        body = client.get("/api/progress", headers={"X-Tenant-Id": tenant}).json()
        return sorted(p["correlation_key"] for p in body["items"])

    everything = ["ka", "kb", "no-row"]
    assert [listed("a"), listed("b")] == ([["ka"], ["kb"]] if multi else [everything] * 2)
    # kb is deleted and a creates it again: b's old record must not reach a.
    items.delete("kb")
    items.scoped("a").upsert_from_event(_event("kb", "e4"))
    assert listed("a") == (["ka"] if multi else everything)
    progress.reset_progress_hub()


def test_broadcast_item_keeps_the_progress_record(multi, items, monkeypatch):
    """Per-person grants filter a progress push by its record."""
    _sockets(multi)
    passed = []

    async def spy(_message, **kwargs):
        passed.append(kwargs["progress"])

    monkeypatch.setattr(get_manager(), "broadcast", spy)
    record = _recorded(items, "ka")
    asyncio.run(get_manager().broadcast_item(items, "ka", {}, multi, progress=record))
    assert passed == [record]


@pytest.mark.parametrize("sent", [None, "browser"], ids=["no-key", "browser-key"])
def test_untrusted_event_push_cannot_claim_a_key(multi, items, sent):
    set_keys({"factory": {"read", "write"}, "browser": {"read", "write", "cockpit"}})
    client = TestClient(create_app())

    def post(key, tenant, api_key):
        headers = {"X-Tenant-Id": tenant} | ({"X-API-Key": api_key} if api_key else {})
        body = _event(key, f"e-{api_key}-{key}", "approved").model_dump(mode="json")
        return client.post("/api/events", json=body, headers=headers).status_code

    try:
        assert post("new", "b", sent) == (403 if multi else 200)
        assert (items.get("new") is None) is multi
        assert post("kb", "b", sent) == 200  # the tenant's own row still updates
        assert post("made", "b", "factory") == 200
        assert items.scoped("b" if multi else "default").get("made") is not None
    finally:
        get_keystore.cache_clear()


def test_an_event_with_no_tenant_header_cannot_move_default_onto_anothers_key(multi, items):
    set_keys({"factory": {"read", "write"}})
    client = TestClient(create_app())

    def post(event_id, headers):
        body = _event("kb", event_id).model_dump(mode="json")
        return client.post("/api/events", json=body, headers={"X-API-Key": "factory"} | headers)

    try:
        assert post("no-header", {}).status_code == (409 if multi else 200)
        if multi:
            assert items.scoped("default").get("kb") is None
        assert post("claimed", {"X-Tenant-Id": "default"}).status_code == 200  # said so
    finally:
        get_keystore.cache_clear()


def _agents_client():
    def handle(request):
        if request.url.path == "/api/capabilities":
            return httpx.Response(200, json={"rmux": True})
        keys = ("ka", "kb", "no-row")
        tasks = [{"id": f"spec-{k}", "status": "coding", "correlation_key": k} for k in keys]
        return httpx.Response(200, json={"tasks": tasks})

    class _Upstream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def __aiter__(self):
            yield b"pane"

    app = create_app()
    app.dependency_overrides[adapters_dep] = lambda: [
        AIFactoryAdapter("http://ai", transport=httpx.MockTransport(handle))
    ]
    app.dependency_overrides[live_agent_connect_dep] = lambda: lambda *_a, **_k: _Upstream()
    return TestClient(app)


def test_live_agent_list(multi, items):
    body = _agents_client().get("/api/live-agents", headers={"X-Tenant-Id": "a"}).json()
    seen = sorted(a["correlation_key"] for a in body["agents"])
    assert seen == (["ka"] if multi else ["ka", "kb", "no-row"])
    assert body["count"] == len(seen)


def test_live_agent_console(multi, items):
    client = _agents_client()
    with client.websocket_connect("/api/live-agents/ka/ws", headers={"X-Tenant-Id": "a"}) as ws:
        assert ws.receive_bytes() == b"pane"
    for key in ("kb", "no-row"):
        url = f"/api/live-agents/{key}/ws"
        with client.websocket_connect(url, headers={"X-Tenant-Id": "a"}) as ws:
            if multi:
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_bytes()
                assert closed.value.code == 4404
            else:
                assert ws.receive_bytes() == b"pane"


def _mcp(client, name, **arguments):
    resp = client.post(
        "/mcp",
        headers={"Authorization": "Bearer live-secret", "X-Tenant-Id": "a"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def test_mcp_reads(multi, items, monkeypatch):
    monkeypatch.setenv("CFACTORY_MCP_SECRET", "live-secret")
    client = TestClient(create_app())
    listed = _mcp(client, "cfactory_list_workitems")
    assert sorted(w["correlation_key"] for w in listed["items"]) == (
        ["ka"] if multi else ["ka", "kb"]
    )
    for tool in ("cfactory_get_workitem", "cfactory_get_timeline"):
        assert ("error" in _mcp(client, tool, correlation_key="kb")) is multi
    total = 1 if multi else 2
    assert _mcp(client, "cfactory_get_rollups")["total_work_items"] == total
    for tenant in ("a", "b"):
        items.scoped(tenant).upsert_from_event(_event(f"k{tenant}", f"f-{tenant}", "failed"))
    anomalies = _mcp(client, "cfactory_get_anomalies")["anomalies"]
    assert {a["correlation_key"] for a in anomalies} == ({"ka"} if multi else {"ka", "kb"})


def test_copilot_board(multi, items):
    asked = []
    copilot = Copilot(items, runner=lambda _q, context, _s: asked.append(context) or "ok")
    app = create_app()
    app.dependency_overrides[copilot_dep] = lambda: copilot
    resp = TestClient(app).post(
        "/api/copilot/ask", json={"question": "where?"}, headers={"X-Tenant-Id": "a"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["work_items_considered"] == (1 if multi else 2)
    assert ("kb" in asked[0]) is not multi


def test_connect_snapshot(multi, items):
    client = TestClient(create_app())
    with client.websocket_connect("/api/ws", headers={"X-Tenant-Id": "a"}) as ws:
        seen = sorted(w["correlation_key"] for w in ws.receive_json()["items"])
    assert seen == (["ka"] if multi else ["ka", "kb"])

"""The live feed and the agent console under project grants (#636, O1-O3, O6)."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from cfactory import config, grants, visibility
from cfactory.access import Identity
from cfactory.adapters import AIFactoryAdapter
from cfactory.api_deps import adapters_dep, live_agent_connect_dep
from cfactory.models import Service
from cfactory.progress import LiveProgress
from cfactory.ws import get_manager
from starlette.websockets import WebSocketDisconnect
from test_live_agent_proxy import PANE, _fake_connect, _router
from test_visibility import FACTORY_KEY, env, headers, make_env  # noqa: F401 — fixtures


class _Socket:
    def __init__(self) -> None:
        self.got: list[dict] = []

    async def accept(self) -> None:
        pass

    async def send_json(self, message: dict) -> None:
        self.got.append(message)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(grants, "monotonic", fake)
    monkeypatch.setattr(visibility.time, "monotonic", fake)
    return fake


def _viewer(env, person, tenant="default", expires=None) -> visibility.Viewer:
    return visibility.Viewer(
        Identity(tenant, f"{person}@example.com", expires or time.time() + 3600),
        env.store,
        env.cards,
        config.get_settings(),
        env.transport,
    )


def _connect(env, *people) -> list[_Socket]:
    async def join():
        sockets = []
        for person in people:
            socket = _Socket()
            viewer = None if person is None else _viewer(env, person)
            await get_manager().connect(socket, None, viewer)
            sockets.append(socket)
        return sockets

    return asyncio.run(join())


def _push(message, progress=None) -> None:
    asyncio.run(get_manager().broadcast(message, progress=progress))


def _workitem(env, key) -> dict:
    return {"type": "workitem", "item": env.store.get(key).model_dump(mode="json")}


def _keys(message: dict) -> set[str]:
    if message["type"] == "snapshot":
        return {i["correlation_key"] for i in message["items"]}
    return {message["item"]["correlation_key"]}


def _progress(env, key, **fields) -> tuple[dict, LiveProgress]:
    record = LiveProgress(
        **{
            "correlation_key": key,
            "service": Service.AIFACTORY,
            "updated_at": datetime.now(UTC),
            "writer": f"aifactory:t-{key}",
            "row": env.store.version(key)[0] if env.store.version(key) else None,
        }
        | fields
    )
    return {"type": "progress", "item": record.model_dump(mode="json")}, record


# ── /api/ws ──────────────────────────────────────────────────────────────────


def test_each_viewer_gets_only_their_projects(env):
    env.items()
    with (
        env.client.websocket_connect("/api/ws", headers=headers("alice")) as alice,
        env.client.websocket_connect("/api/ws", headers=headers("bob")) as bob,
        env.client.websocket_connect("/api/ws", headers=headers("owner")) as owner,
    ):
        assert _keys(alice.receive_json()) == {"alpha-1"}
        assert _keys(bob.receive_json()) == {"beta-1"}
        assert _keys(owner.receive_json()) == {"alpha-1", "beta-1", "loose-1"}
        for key in ("loose-1", "beta-1", "alpha-1"):
            body = {"correlation_key": key, "service": "aifactory", "task_id": f"t-{key}"}
            repo = {"beta-1": "acme/beta", "alpha-1": "acme/alpha"}.get(key)
            response = env.client.post(
                "/api/events",
                json=body | {"status": "coding", "repo": repo, "id": f"ws-{key}"},
                headers={"Authorization": f"Bearer {FACTORY_KEY}"},
            )
            assert response.status_code == 200
        # The next thing each member sees is their own item: nothing else came first.
        assert _keys(alice.receive_json()) == {"alpha-1"}
        assert _keys(bob.receive_json()) == {"beta-1"}
        assert [_keys(owner.receive_json()) for _ in range(3)] == [
            {"loose-1"},
            {"beta-1"},
            {"alpha-1"},
        ]


def test_progress_reaches_members_of_its_row_and_org_admins(env):
    env.items()
    alice, bob, owner, keyed = _connect(env, "alice", "bob", "owner", None)
    _push(*_progress(env, "alpha-1"))
    _push(*_progress(env, "gone-1"))  # no work-item row
    _push(*_progress(env, "alpha-1", writer="aifactory:other"))
    _push(*_progress(env, "alpha-1", row=datetime(2020, 1, 1)))  # a replaced row
    assert [_keys(m) for m in alice.got] == [{"alpha-1"}]
    assert bob.got == []
    assert len(owner.got) == len(keyed.got) == 4


def test_a_reused_key_delivers_nothing_of_the_old_project(env):
    env.items()
    alice, bob = _connect(env, "alice", "bob")
    workitem = _workitem(env, "alpha-1")
    snapshot = {"type": "snapshot", "items": [workitem["item"]]}
    progress = _progress(env, "alpha-1")
    env.store.delete("alpha-1")
    env.event("alpha-1", "acme/beta", task_id="next")
    _push(workitem)
    _push(*progress)
    _push(snapshot)
    _push({"type": "something-else"})
    assert [_keys(m) for m in alice.got] == [set()]  # the rebuilt snapshot only
    assert [_keys(m) for m in bob.got] == [{"alpha-1"}, {"alpha-1", "beta-1"}]
    assert bob.got[0]["item"]["aifactory"]["task_id"] == "next"


def test_one_failing_identity_does_not_stop_the_others(env, clock):
    env.items()
    env.down.add("bob")
    alice, bob = _connect(env, "alice", "bob")
    _push(_workitem(env, "alpha-1"))
    assert len(alice.got) == 1 and bob.got == []
    env.down.clear()
    clock.now += 9
    _push(_workitem(env, "beta-1"))
    assert bob.got == []  # the failure is remembered
    clock.now += 2
    _push(_workitem(env, "beta-1"))
    assert [_keys(m) for m in bob.got] == [{"beta-1"}]
    assert ("default", "bob@example.com") not in visibility._unavailable


def test_a_removed_role_stops_pushes_within_the_grants_ttl(env, clock):
    env.items()
    (alice,) = _connect(env, "alice")
    _push(_workitem(env, "alpha-1"))
    env.people["alice"] = (False, {})
    clock.now += 30
    _push(_workitem(env, "alpha-1"))
    clock.now += 31
    _push(_workitem(env, "alpha-1"))
    assert len(alice.got) == 2


def test_an_expired_viewer_is_sent_nothing(env):
    env.items()

    async def run() -> _Socket:
        socket = _Socket()
        viewer = _viewer(env, "owner", expires=time.time() - 1)
        await get_manager().connect(socket, None, viewer)
        await get_manager().broadcast(_workitem(env, "alpha-1"))
        return socket

    assert asyncio.run(run()).got == []


def test_a_viewer_expiring_during_a_slow_send_is_sent_nothing(env, monkeypatch):
    env.items()
    expires = time.time() + 600

    class _Slow(_Socket):
        async def send_json(self, message: dict) -> None:
            monkeypatch.setattr(visibility.time, "time", lambda: expires + 1)
            await super().send_json(message)

    async def run() -> tuple[_Socket, _Socket]:
        slow, late = _Slow(), _Socket()
        await get_manager().connect(slow, None, _viewer(env, "owner"))
        await get_manager().connect(late, None, _viewer(env, "alice", expires=expires))
        await get_manager().broadcast(_workitem(env, "alpha-1"))
        return slow, late

    slow, late = asyncio.run(run())
    assert len(slow.got) == 1
    assert late.got == []


def test_a_role_removed_during_a_slow_send_is_honoured(env, clock):
    env.items()

    class _Slow(_Socket):
        async def send_json(self, message: dict) -> None:
            env.people["alice"] = (False, {})
            clock.now += 120
            await super().send_json(message)

    async def run() -> list[_Socket]:
        sockets = [_Slow(), _Socket(), _Socket()]
        for socket, person in zip(sockets, ("owner", "alice", "owner"), strict=True):
            await get_manager().connect(socket, None, _viewer(env, person))
        await get_manager().broadcast(_workitem(env, "alpha-1"))
        return sockets

    slow, removed, kept = asyncio.run(run())
    assert len(slow.got) == 1 and len(kept.got) == 1
    assert removed.got == []


def test_a_role_removed_during_slow_filtering_is_honoured(env, clock, monkeypatch):
    env.items()
    render = visibility._render_all

    def slow_render(*args):
        out = render(*args)
        if env.people["alice"] != (False, {}):  # only the first pass stalls
            env.people["alice"] = (False, {})
            clock.now += 120
        return out

    monkeypatch.setattr(visibility, "_render_all", slow_render)
    removed, kept = _connect(env, "alice", "owner")
    _push(_workitem(env, "alpha-1"))
    assert removed.got == []
    assert len(kept.got) == 1


@pytest.mark.parametrize(("retry_seconds", "sent", "made"), [(30, 1, 2), (120, 0, 3)])
def test_the_second_pass_is_bounded_by_the_grants_ttl(
    env, clock, monkeypatch, retry_seconds, sent, made
):
    env.items()
    render = visibility._render_all
    passes = []

    def slow_render(*args):
        out = render(*args)
        passes.append(1)
        if len(passes) == 1:
            clock.now += 2  # makes the batch's decision stale
        else:
            if sent == 0:
                env.people["alice"] = (False, {})
            clock.now += retry_seconds
        return out

    monkeypatch.setattr(visibility, "_render_all", slow_render)
    (alice,) = _connect(env, "alice")
    _push(_workitem(env, "alpha-1"))
    assert (len(passes), len(alice.got)) == (made, sent)


def test_a_filtered_socket_is_never_handed_the_whole_board(env, monkeypatch):
    env.items()
    manager, handed = get_manager(), []
    send = manager.send

    async def spy(websocket, message):
        handed.append(len(message["items"]))
        await send(websocket, message)

    monkeypatch.setattr(manager, "send", spy)
    with env.client.websocket_connect("/api/ws", headers=headers("alice")) as alice:
        assert _keys(alice.receive_json()) == {"alpha-1"}
    assert handed == [0]


def test_a_viewer_gets_nothing_of_another_tenant(make_env):
    env = make_env(MULTI_TENANT="true")
    with (
        env.client.websocket_connect("/api/ws", headers=headers("alice")) as alice,
        env.client.websocket_connect("/api/ws", headers=headers("owner")) as owner,
    ):
        assert alice.receive_json()["items"] == owner.receive_json()["items"] == []
        for tenant, key in (("other", "theirs-1"), ("default", "ours-1")):
            body = {"correlation_key": key, "service": "aifactory", "task_id": "t"}
            response = env.client.post(
                "/api/events",
                json=body | {"status": "coding", "repo": "acme/alpha"},
                headers={"Authorization": f"Bearer {FACTORY_KEY}", "X-Tenant-Id": tenant},
            )
            assert response.status_code == 200
        assert _keys(alice.receive_json()) == _keys(owner.receive_json()) == {"ours-1"}


def test_the_socket_closes_when_the_token_expires(env, monkeypatch):
    env.items()
    expires = int(time.time()) + 300
    # Only the socket's clock: the token still verifies, and the socket has 0.2 s of it left.
    clock = SimpleNamespace(time=lambda: expires - 0.2, monotonic=time.monotonic)
    monkeypatch.setattr(visibility, "time", clock)
    with env.client.websocket_connect("/api/ws", headers=headers("alice", exp=expires)) as socket:
        socket.receive_json()
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1008


def _refused(env, path, sent) -> int:
    with pytest.raises(WebSocketDisconnect) as closed:
        with env.client.websocket_connect(path, headers=sent) as socket:
            socket.receive_json()
    return closed.value.code


@pytest.mark.parametrize("path", ["/api/ws", "/api/live-agents/alpha-1/ws"])
@pytest.mark.parametrize(
    "sent",
    [
        headers(),  # browser key, no token
        headers("alice") | {"Origin": "https://elsewhere.test"},
        {k: v for k, v in headers("alice").items() if k != "Origin"},
        headers("alice") | {"Origin": "null"},
        {},  # no key
        headers("alice", key="cfk_wrong00000000000000"),
    ],
)
def test_refused_upgrades(env, path, sent):
    env.items()
    assert _refused(env, path, sent) == 1008


@pytest.mark.parametrize("origin", ["http://testserver", "http://localhost:3110"])
def test_this_host_and_the_cors_list_are_allowed_origins(env, origin):
    with env.client.websocket_connect("/api/ws", headers=headers("alice") | {"Origin": origin}) as s:
        assert s.receive_json()["type"] == "snapshot"


def test_a_factory_key_alone_is_served_as_before(env):
    env.items()
    sent = {"Authorization": f"Bearer {FACTORY_KEY}"}
    with env.client.websocket_connect("/api/ws", headers=sent) as socket:
        assert _keys(socket.receive_json()) == {"alpha-1", "beta-1", "loose-1"}


# ── the agent console ────────────────────────────────────────────────────────


def _console(env, task_id, key, dialled=None):
    adapter = AIFactoryAdapter(
        "http://ai",
        transport=_router(tasks=[{"id": task_id, "status": "coding", "correlation_key": key}]),
    )
    env.app.dependency_overrides[adapters_dep] = lambda: [adapter]
    env.app.dependency_overrides[live_agent_connect_dep] = lambda: _fake_connect([PANE], dialled)


def _watch(env, key, person):
    with env.client.websocket_connect(
        f"/api/live-agents/{key}/ws", headers=headers(person)
    ) as socket:
        return socket.receive()


def test_a_member_watches_their_own_console(env):
    env.items()
    _console(env, "t-alpha-1", "alpha-1")
    assert _watch(env, "alpha-1", "alice")["bytes"] == PANE


@pytest.mark.parametrize(
    ("task_id", "key", "person"),
    [
        ("t-alpha-1", "alpha-1", "bob"),  # hidden
        ("t-new", "nope-1", "alice"),  # unknown item
        ("t-unrecorded", "alpha-1", "alice"),  # visible item, another task
    ],
)
def test_hidden_and_unknown_consoles_answer_alike(env, task_id, key, person):
    env.items()
    dialled: dict = {}
    _console(env, task_id, key, dialled)
    frame = _watch(env, key, person)
    assert (frame["code"], frame["reason"]) == (4404, "no live agent for key")
    assert dialled == {}


def test_the_console_judges_what_the_task_reports_now(env):
    env.items()
    gate = visibility.ConsoleGate(_viewer(env, "alice"), "alpha-1")
    assert gate.allowed("t-alpha-1", "acme/alpha")
    assert not gate.allowed("t-alpha-1", "acme/beta")


def test_the_console_gate_follows_grants_and_writers(env, clock):
    env.items()
    gate = visibility.ConsoleGate(_viewer(env, "alice"), "alpha-1")
    assert gate.allowed("t-alpha-1")
    env.event("alpha-1", None, task_id="no-repo")  # the item now has no project
    clock.now += 6
    assert not gate.allowed("t-alpha-1")

    env.event("beta-1", "acme/beta")
    gate = visibility.ConsoleGate(_viewer(env, "bob"), "beta-1")
    assert gate.allowed("t-beta-1")
    env.people["bob"] = (False, {})
    clock.now += 61
    assert not gate.allowed("t-beta-1")
    env.down.add("bob")
    clock.now += 61
    assert not gate.allowed("t-beta-1")


def test_a_role_removed_during_a_slow_item_lookup_closes_the_console(env, clock, monkeypatch):
    env.items()
    gate = visibility.ConsoleGate(_viewer(env, "alice"), "alpha-1")
    load = gate._load

    def slow_load():
        out = load()
        env.people["alice"] = (False, {})
        clock.now += 120
        return out

    monkeypatch.setattr(gate, "_load", slow_load)
    assert not gate.allowed("t-alpha-1")

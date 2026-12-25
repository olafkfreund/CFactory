"""A work item is unique per tenant and correlation key (#710)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from alembic import command
from cfactory import api_deps, config
from cfactory.adapters import hydrate
from cfactory.adapters.base import AdapterItem
from cfactory.db import alembic_config, bootstrap_schema
from cfactory.live_agent_proxy import resolve_task
from cfactory.models import CompletionEvent, Service
from cfactory.store import WorkItemStore
from cfactory.ws import ConnectionManager
from sqlalchemy import create_engine, event, inspect, text
from starlette.websockets import WebSocketDisconnect
from test_tenant_live import _agents_client

_OLD_HEAD = "b4f7a1c92d35"
_NEW = "ix_work_items_tenant_id_correlation_key"
_OLD = "ix_work_items_correlation_key"


@pytest.fixture
def url(tmp_path):
    return f"sqlite:///{tmp_path / 'cfactory.db'}"


def _sql(url, *statements):
    engine = create_engine(url)
    with engine.begin() as conn:
        result = [conn.execute(text(s)) for s in statements][-1]
        rows = [tuple(r) for r in result] if result.returns_rows else []
    engine.dispose()
    return rows


def _rows(url):
    return _sql(url, "SELECT * FROM work_items ORDER BY id")


def _indexes(url):
    engine = create_engine(url)
    found = {
        i["name"]: (tuple(i["column_names"]), bool(i["unique"]))
        for i in inspect(engine).get_indexes("work_items")
    }
    engine.dispose()
    return found


def _old_database(url):
    """The schema as it was before #710, with rows in two tenants."""
    command.upgrade(alembic_config(url), _OLD_HEAD)
    assert _indexes(url)[_OLD] == (("correlation_key",), True)
    for tenant, key in (("default", "K-1"), ("default", "K-2"), ("b", "K-3")):
        _sql(
            url,
            "INSERT INTO work_items (correlation_key, tenant_id, pfactory, aifactory,"  # noqa: S608
            " tfactory, timeline, created_at, updated_at) VALUES"
            f" ('{key}', '{tenant}', '{{}}', '{{}}', '{{}}', '[]',"
            " '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
        )
    return _rows(url)


def _assert_upgraded(url, before):
    assert _rows(url) == before
    assert _indexes(url)[_NEW] == (("tenant_id", "correlation_key"), True)
    assert _indexes(url)[_OLD] == (("correlation_key",), False)


def _event(key, event_id, status="coding"):
    return CompletionEvent(
        id=event_id,
        correlation_key=key,
        service=Service.AIFACTORY,
        task_id=f"t-{event_id}",
        status=status,
        updated_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("stamped", [True, False], ids=["upgraded", "adopted"])
def test_an_old_database_upgrades_and_keeps_its_rows(url, stamped):
    before = _old_database(url)
    if not stamped:  # made by create_all: stamped at head, no revision runs
        _sql(url, "DROP TABLE alembic_version")
    for _ in range(2):  # a second start changes nothing
        bootstrap_schema(url)
        store = WorkItemStore(url)
        _assert_upgraded(url, before)
    item, applied = store.scoped("b").upsert_from_event(_event("K-1", "e1"))
    assert applied and item.correlation_key == "K-1"
    assert store.scoped("default").get("K-1").timeline == []


@pytest.mark.parametrize("old_dropped", [True, False], ids=["dropped", "still_unique"])
@pytest.mark.parametrize("stamped", [True, False], ids=["upgraded", "adopted"])
def test_a_half_done_upgrade_resumes(url, stamped, old_dropped):
    before = _old_database(url)
    _sql(url, f"CREATE UNIQUE INDEX {_NEW} ON work_items (tenant_id, correlation_key)")
    if old_dropped:
        _sql(url, f"DROP INDEX {_OLD}")
    if not stamped:
        _sql(url, "DROP TABLE alembic_version")
    bootstrap_schema(url)
    WorkItemStore(url)
    _assert_upgraded(url, before)


def test_single_tenant_behaves_as_before(url):
    _old_database(url)
    bootstrap_schema(url)
    store = WorkItemStore(url)  # unscoped: multi-tenancy off
    store.upsert_from_event(_event("K-3", "e1"))  # b's row from an earlier run: no twin
    store.upsert_from_event(_event("K-1", "e2"))
    assert sorted(i.correlation_key for i in store.list()) == ["K-1", "K-2", "K-3"]


def test_downgrade_restores_the_old_index_and_refuses_shared_keys(url):
    _old_database(url)
    bootstrap_schema(url)
    command.downgrade(alembic_config(url), _OLD_HEAD)
    assert _indexes(url)[_OLD] == (("correlation_key",), True)
    assert _NEW not in _indexes(url)

    bootstrap_schema(url)
    WorkItemStore(url).scoped("b").upsert_from_event(_event("K-1", "e1"))
    before = _rows(url)
    with pytest.raises(RuntimeError, match="K-1"):
        command.downgrade(alembic_config(url), _OLD_HEAD)
    _assert_upgraded(url, before)


def test_two_tenants_hold_the_same_key(url):
    store = WorkItemStore(url)
    a, b = store.scoped("a"), store.scoped("b")
    a.upsert_from_event(_event("FCT-1", "ea"))
    b.upsert_from_event(_event("FCT-1", "eb", status="done"))
    assert [e.id for e in a.get("FCT-1").timeline] == ["ea"]
    assert [e.id for e in b.get("FCT-1").timeline] == ["eb"]
    task = ("FCT-1", Service.AIFACTORY, "nobodys-task")
    assert a.listed([task]) == b.listed([task]) == set()  # no default row: nobody's
    store.scoped("default").upsert_from_event(_event("FCT-1", "ed"))
    assert store.get("FCT-1").timeline[0].id == "ea"  # unscoped: the oldest
    assert store.reports(["FCT-1"]) == a.reports(["FCT-1"])
    assert store.scoped("default").listed([task]) == {task}
    assert a.listed([task]) == set()


def test_retenant_skips_a_key_the_tenant_already_has(url):
    store = WorkItemStore(url)
    store.scoped("default").upsert_from_event(_event("FCT-1", "ed"))
    store.scoped("default").upsert_from_event(_event("FCT-2", "e2"))
    store.scoped("a").upsert_from_event(_event("FCT-1", "ea"))
    assert store.retenant("a", ["FCT-1", "FCT-2"]) == 1
    assert store.scoped("default").get("FCT-1") is not None
    assert store.scoped("a").get("FCT-2") is not None


class _Socket:
    def __init__(self):
        self.sent = []

    async def accept(self):
        pass

    async def send_json(self, message):
        self.sent.append(message)


def test_a_push_carries_the_receiving_tenants_own_item(url, monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    store = WorkItemStore(url)
    mine, _ = store.scoped("a").upsert_from_event(_event("FCT-1", "ea"))
    store.scoped("b").upsert_from_event(_event("FCT-1", "eb"))
    manager, a, b = ConnectionManager(), _Socket(), _Socket()

    async def push():
        await manager.connect(a, "a")
        await manager.connect(b, "b")
        message = {"type": "workitem", "item": mine.model_dump(mode="json")}
        await manager.broadcast_item(store, "FCT-1", message, True)

    asyncio.run(push())
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()
    assert [e["id"] for e in a.sent[0]["item"]["timeline"]] == ["ea"]
    assert [e["id"] for e in b.sent[0]["item"]["timeline"]] == ["eb"]


@pytest.mark.usefixtures("multi")
def test_a_tenants_own_write_is_pushed_to_that_tenant_only(url):
    store = WorkItemStore(url)
    for tenant in ("a", "b"):
        store.scoped(tenant).upsert_from_event(_event("FCT-1", f"e{tenant}"))
    manager, a, b = ConnectionManager(), _Socket(), _Socket()

    async def push():
        await manager.connect(a, "a")
        await manager.connect(b, "b")
        await manager.broadcast_item(store.scoped("a"), "FCT-1", {"type": "workitem"}, True)

    asyncio.run(push())
    assert (len(a.sent), len(b.sent)) == (1, 0)


@pytest.fixture
def multi(monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    yield
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()


def _listed(task_id, title="t", status="failed", key="FCT-1"):
    return AdapterItem(
        service=Service.AIFACTORY,
        correlation_key=key,
        task_id=task_id,
        title=title,
        status=status,
    )


def _own(store, tenant, task_id, key="FCT-1"):
    event_ = _event(key, f"e-{tenant}-{task_id}").model_copy(update={"task_id": task_id})
    store.scoped(tenant).upsert_from_event(event_)


def _task(store, tenant, key="FCT-1"):
    item = store.scoped(tenant).get(key)
    return item and item.aifactory.task_id


@pytest.mark.usefixtures("multi")
def test_a_polled_task_never_lands_on_another_tenants_older_row(url):
    store = WorkItemStore(url)
    _own(store, "b", "task-b")
    _own(store, "default", "task-d")
    before = store.scoped("b").get("FCT-1")

    items = [_listed("task-new", title="default only")]
    hydrate(store, items)
    written = store.record_writers(items)

    assert _task(store, "default") == "task-new"
    assert store.scoped("b").get("FCT-1") == before
    assert set(store.scoped("b").reports(["FCT-1"])["FCT-1"]) == {"aifactory:task-b"}
    assert written == {("FCT-1", "aifactory:task-new"): store.scoped("default").version("FCT-1")[0]}

    hydrate(store, [_listed("task-b")])  # b's own task still reaches b's row
    assert store.scoped("b").get("FCT-1").aifactory.status == "failed"
    assert _task(store, "default") == "task-new"


@pytest.mark.usefixtures("multi")
def test_deleting_an_item_does_not_hand_its_tasks_to_another_tenant(url):
    store = WorkItemStore(url)
    _own(store, "default", "task-d")
    _own(store, "b", "task-b")
    store.scoped("default").delete("FCT-1")
    task = ("FCT-1", Service.AIFACTORY, "task-d")
    assert store.scoped("b").listed([task]) == set()

    hydrate(store, [_listed("task-d")])

    assert (_task(store, "default"), _task(store, "b")) == ("task-d", "task-b")
    assert store.scoped("b").listed([task]) == set()
    assert store.scoped("default").listed([task]) == {task}


@pytest.mark.usefixtures("multi")
@pytest.mark.parametrize("owner", ["a", "b"])
def test_live_agents_and_console_go_to_the_tasks_tenant_only(url, monkeypatch, owner):
    """Two tenants hold ``ka``; the upstream's ``spec-ka`` is the owner's."""
    store = WorkItemStore(url)
    other = "b" if owner == "a" else "a"
    _own(store, other, "spec-other", key="ka")
    _own(store, owner, "spec-ka", key="ka")
    monkeypatch.setattr(api_deps, "get_store", lambda: store)
    client = _agents_client()

    for tenant, seen in ((owner, 1), (other, 0)):
        headers = {"X-Tenant-Id": tenant}
        assert client.get("/api/live-agents", headers=headers).json()["count"] == seen
        with client.websocket_connect("/api/live-agents/ka/ws", headers=headers) as ws:
            if seen:
                assert ws.receive_bytes() == b"pane"
            else:
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_bytes()
                assert closed.value.code == 4404


def test_the_console_skips_another_tenants_earlier_task():
    class Upstream:
        def list_items(self):
            return [_listed("other"), _listed("mine")]

    assert resolve_task(Upstream(), "FCT-1").task_id == "other"
    assert resolve_task(Upstream(), "FCT-1", lambda t: t == "mine").task_id == "mine"
    assert resolve_task(Upstream(), "FCT-1", lambda _: False) is None


def test_the_unscoped_read_orders_by_id(url):
    store = WorkItemStore(url)
    seen: list[str] = []
    event.listen(store._engine, "before_cursor_execute", lambda *a: seen.append(a[2]))
    store.get("FCT-1")
    assert "ORDER BY work_items.id" in seen[-1]

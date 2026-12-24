"""The audit trail and refresh counts stop at the caller's tenant (#679)."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from cfactory import api_deps, card_ops, config, git_config_ops, mcp
from cfactory.adapters import AdapterError
from cfactory.api_deps import action_transport_dep, adapters_dep, cards_store_dep, store_dep
from cfactory.app import app
from cfactory.audit import AuditEntry, AuditStore
from cfactory.cards import CardStore
from cfactory.db import alembic_config
from cfactory.git_install import CALLBACK_PATH
from cfactory.store import WorkItemStore
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text

ACME = {"X-Tenant-Id": "acme"}
GLOBEX = {"X-Tenant-Id": "globex"}


@pytest.fixture(params=[True, False], ids=["multi", "single"])
def multi(request, monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", str(request.param).lower())
    config.reset_settings()
    yield request.param
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()


@pytest.fixture
def audit(tmp_path, monkeypatch):
    store = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="test-chain-secret")  # noqa: S106 - a test key
    monkeypatch.setattr(api_deps, "get_audit_store", lambda: store)
    return store


@pytest.fixture
def api(tmp_path, audit, multi):  # noqa: ARG001 - fixtures
    items = WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")
    app.dependency_overrides[store_dep] = lambda: items
    app.dependency_overrides[action_transport_dep] = lambda: httpx.MockTransport(
        lambda _req: httpx.Response(200, json={})
    )
    app.dependency_overrides[adapters_dep] = lambda: []
    yield TestClient(app)
    app.dependency_overrides.clear()


def _act(api, key, headers):
    body = {
        "kind": "recover",
        "correlation_key": key,
        "target_service": "aifactory",
        "method": "POST",
        "endpoint": "/api/tasks/ai-7/recover",
        "payload": {"correlation_key": key, "issue_number": 7},
        "rationale": "hand off",
    }
    assert api.post("/api/actions/execute", json=body, headers=headers).status_code == 200


def _keys(api, headers, query=""):
    body = api.get(f"/api/audit{query}", headers=headers).json()
    assert body["count"] == len(body["entries"])
    return sorted(e["correlation_key"] for e in body["entries"])


def test_the_list_is_the_callers_tenant(api, audit, multi):
    audit.record(  # as written before the column, or by an unbound socket
        actor="local",
        kind="recover",
        correlation_key="0",
        target_service="aifactory",
        endpoint="/x",
        status_code=200,
        ok=True,
    )
    _act(api, "1", ACME)
    _act(api, "2", GLOBEX)
    _act(api, "3", {})
    everything = ["0", "1", "2", "3"]
    for query in ("", "?after_id=0"):
        assert _keys(api, ACME, query) == (["1"] if multi else everything)
        assert _keys(api, GLOBEX, query) == (["2"] if multi else everything)
        assert _keys(api, {}, query) == (["0", "3"] if multi else everything)
    assert audit.verify() == []


def test_only_the_deployment_reads_the_chain_report(api, multi):
    _act(api, "1", ACME)
    assert api.get("/api/audit/chain", headers=ACME).status_code == (403 if multi else 200)
    _act(api, "2", GLOBEX)
    report = api.get("/api/audit/chain", headers={}).json()
    assert report["verdict"] == "ok"


def test_the_chain_report_stays_cached_across_requests(api):
    first = api.get("/api/audit/chain").json()
    assert api.get("/api/audit/chain").json()["checked_at"] == first["checked_at"]


class _Adapter:
    class service:  # noqa: N801 - mimics the enum
        value = "aifactory"

    def list_items(self):
        raise AdapterError("down")

    def close(self):
        pass


def test_refresh_counts_are_for_the_deployment(api, multi):
    app.dependency_overrides[adapters_dep] = lambda: [_Adapter()]
    assert api.post("/api/refresh", headers=ACME).json()["refreshed"].keys() == (
        set() if multi else {"aifactory"}
    )
    app.dependency_overrides[adapters_dep] = lambda: [_Adapter()]
    assert "aifactory" in api.post("/api/refresh").json()["refreshed"]


@pytest.fixture
def tenants_on(monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    yield
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()


@pytest.mark.parametrize(("owner", "forged"), [("acme", "globex"), ("acme", None), (None, "acme")])
def test_the_tenant_is_signed(tmp_path, tenants_on, owner, forged):  # noqa: ARG001 - fixture
    url = f"sqlite:///{tmp_path / 'signed.db'}"
    store = AuditStore(url, hmac_secret="test-chain-secret")  # noqa: S106 - a test key
    entry = (store.scoped(owner) if owner else store).record(
        actor="local",
        kind="recover",
        correlation_key="1",
        target_service="aifactory",
        endpoint="/x",
        status_code=200,
        ok=True,
    )
    assert store.verify() == []
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("UPDATE audit_entries SET tenant_id = :t"), {"t": forged})
    engine.dispose()
    assert store.verify() == [entry.id]


def test_a_credential_read_belongs_to_the_card_stores_tenant(tmp_path, audit, multi):
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    cards.scoped("acme")._audit_credential(audit, "system", kind="k", ok=True)
    if multi:
        assert [e.correlation_key for e in audit.scoped("acme").list()] == ["tenant:acme"]
        assert audit.scoped("globex").list() == []
    else:
        assert audit.scoped("acme") is audit


def test_an_existing_database_gains_the_column_and_keeps_its_chain(tmp_path):
    url = f"sqlite:///{tmp_path / 'old.db'}"
    store = AuditStore(url, hmac_secret="test-chain-secret")  # noqa: S106 - a test key
    store.record(
        actor="local",
        kind="recover",
        correlation_key="1",
        target_service="aifactory",
        endpoint="/x",
        status_code=200,
        ok=True,
    )
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_audit_entries_tenant_id"))
        conn.execute(text("ALTER TABLE audit_entries DROP COLUMN tenant_id"))
    reopened = AuditStore(url, hmac_secret="test-chain-secret")  # noqa: S106 - a test key
    assert reopened.verify() == []
    assert "tenant_id" in {c["name"] for c in inspect(engine).get_columns("audit_entries")}
    engine.dispose()


@pytest.mark.parametrize("given", [True, False])
def test_an_mcp_write_belongs_to_the_callers_tenant(  # noqa: PLR0913 - fixtures
    tmp_path, audit, multi, monkeypatch, given
):
    monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    request = Request({"type": "http", "headers": [(b"x-tenant-id", b"acme")]})
    monkeypatch.setattr(api_deps, "get_cards_store", lambda: cards)
    passed = cards.scoped("acme") if multi else cards
    ctx = mcp._tool_context(request, dev_open=True, cards=passed if given else None)
    ctx.audit.audit.record(
        actor="local",
        kind="k",
        correlation_key="1",
        target_service="cfactory",
        endpoint="/mcp",
        status_code=200,
        ok=True,
    )
    assert len(audit.scoped("acme").list()) == 1
    assert len(audit.scoped("globex").list()) == (0 if multi else 1)


def test_a_finished_install_belongs_to_the_connections_tenant(api, audit, multi, monkeypatch):
    done = SimpleNamespace(tenant="acme", provider="github", account="")
    monkeypatch.setattr(git_config_ops, "complete_git_install", lambda *_a, **_k: done)

    page = api.get(CALLBACK_PATH, params={"state": "s", "installation_id": "1"}, headers=GLOBEX)

    assert page.status_code == 200
    assert len(audit.scoped("acme").list()) == 1
    assert len(audit.scoped("globex").list()) == (0 if multi else 1)


@pytest.fixture
def callback(api, tmp_path):
    cards = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")

    def header_scoped(request: Request) -> CardStore:
        return cards.scoped(config.resolve_tenant(request.headers.get("x-tenant-id")))

    app.dependency_overrides[cards_store_dep] = header_scoped
    return api


@pytest.mark.parametrize(
    "params",
    [
        {"error": "access_denied", "state": "s"},
        {},
        {"state": "forged", "installation_id": "1"},
    ],
    ids=["cancelled", "no-state", "forged-state"],
)
def test_a_refused_callback_writes_nothing(callback, audit, params):
    callback.get(CALLBACK_PATH, params=params, headers=ACME)

    assert audit.list() == []


def test_a_failed_callback_records_no_tenant(callback, audit, multi, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("provider library broke")

    monkeypatch.setattr(git_config_ops, "complete_git_install", boom)

    page = callback.get(CALLBACK_PATH, params={"state": "s"}, headers=ACME)

    assert page.status_code == 400
    [row] = audit.list()
    assert (row.correlation_key, row.ok) == ("tenant:default", False)
    with audit._session() as session:
        assert session.scalars(select(AuditEntry.tenant_id)).all() == [None]
    assert len(audit.scoped("acme").list()) == (0 if multi else 1)


@pytest.mark.parametrize("extra", [{}, {"orphaned_upstream_id": "ai-9"}], ids=["sent", "orphan"])
def test_a_nobody_typed_dispatch_belongs_to_its_card(audit, multi, extra):
    ctx = card_ops.AuditContext(audit, "sequence", endpoint="progress-poll")

    card_ops.record_dispatch(ctx, "c-1", {"tenant_id": "acme", **extra})

    assert len(audit.scoped("acme").list()) == 1
    assert len(audit.scoped("globex").list()) == (0 if multi else 1)


def test_the_migration_adds_the_column_and_takes_it_away(tmp_path):
    url = f"sqlite:///{tmp_path / 'migrated.db'}"

    def names() -> tuple[bool, bool]:
        table = inspect(create_engine(url))
        return (
            "tenant_id" in {c["name"] for c in table.get_columns("audit_entries")},
            "ix_audit_entries_tenant_id" in {i["name"] for i in table.get_indexes("audit_entries")},
        )

    command.upgrade(alembic_config(url), "b4f7a1c92d35")
    assert names() == (True, True)
    command.downgrade(alembic_config(url), "e1a6c3f0b636")
    assert names() == (False, False)

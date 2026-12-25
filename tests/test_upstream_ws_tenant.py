"""#709: with multi-tenant on, a socket without an org binding is the default tenant's."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime

import pytest
from cfactory import config, upstream_ws
from cfactory.audit import AuditStore
from cfactory.cards import CardCreate, CardStore
from cfactory.models import Service
from cfactory.store import WorkItemStore
from cfactory.upstream_ws import parse_upstream_message
from cfactory.ws import ConnectionManager
from sqlalchemy.exc import IntegrityError

KEY = "task-7"


def _raw(status="done", task_id="ai-b", key=KEY):
    return json.dumps({"correlation_key": key, "task_id": task_id, "status": status})


@pytest.fixture
def cards(tmp_path, monkeypatch):
    store = CardStore(f"sqlite:///{tmp_path / 'cards.db'}")
    audit = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="test-chain-secret")  # noqa: S106
    monkeypatch.setattr(upstream_ws, "get_cards_store", lambda: store)
    monkeypatch.setattr(upstream_ws, "get_audit_store", lambda: audit)
    return store


@pytest.fixture
def items(tmp_path):
    return WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")


@pytest.fixture
def single(monkeypatch):
    monkeypatch.delenv("CFACTORY_MULTI_TENANT", raising=False)
    config.reset_settings()


@pytest.fixture
def multi(monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    yield
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()


def _card(cards, tenant):
    """``tenant``'s FCT-1 on the shared key, its code stage sent as ``ai-<tenant>``."""
    store = cards.scoped(tenant)
    store.create(CardCreate(title=tenant, tier="low"))
    code = {
        "service": "aifactory",
        "status": "dispatched",
        "ref": f"ai-{tenant}",
        "dispatched_at": datetime.now(UTC).isoformat(),
    }
    store.update("FCT-1", {"correlation_key": KEY})
    store.update_stage_runs(
        "FCT-1", lambda runs: ({**runs, "code": code}, {"status": "in_progress"})
    )


def _send(items, tenant=None, **event):
    return asyncio.run(
        upstream_ws.handle_message(
            Service.AIFACTORY, _raw(**event), items, ConnectionManager(), tenant
        )
    )


def _code(cards, tenant):
    return cards.scoped(tenant).get("FCT-1").stage_runs["code"]["status"]


def _own_item(items, tenant):
    items.scoped(tenant).upsert_from_event(
        parse_upstream_message(Service.AIFACTORY, _raw("coding"))
    )


def _status(items, tenant):
    return items.scoped(tenant).get(KEY).aifactory.status


@pytest.mark.usefixtures("multi")
def test_no_org_binding_settles_the_default_card_only(cards, items):
    _card(cards, "default")
    _card(cards, "b")

    _send(items, task_id="ai-default")
    assert (_code(cards, "default"), _code(cards, "b")) == ("done", "dispatched")
    assert items.scoped("default").get(KEY) is not None

    _send(items, task_id="ai-b")
    assert _code(cards, "b") == "dispatched"


@pytest.mark.usefixtures("multi")
def test_no_org_binding_leaves_another_tenants_card_and_work_item(cards, items):
    _card(cards, "b")
    _own_item(items, "b")

    assert _send(items) is not None
    assert _code(cards, "b") == "dispatched"
    assert _status(items, "b") == "coding"


@pytest.mark.usefixtures("multi")
def test_an_org_bound_socket_still_reaches_its_tenant(cards, items, caplog):
    _card(cards, "b")
    _own_item(items, "b")

    _send(items, "b")
    assert (_code(cards, "b"), _status(items, "b")) == ("done", "done")

    # Another binding on b's key is dropped, not raised out of the subscriber.
    with caplog.at_level(logging.WARNING, logger=upstream_ws.log.name):
        assert _send(items, "a", status="failed") is not None
    assert "belongs to another tenant" in caplog.text
    assert _status(items, "b") == "done"


@pytest.mark.usefixtures("multi")
def test_an_unbound_socket_that_reads_a_new_key_first_owns_it(cards, items):
    """Known limit: keys are unique across tenants, so a service-wide primary key
    takes b's new key for ``default`` and b's own socket then drops it."""
    _card(cards, "b")

    _send(items, status="coding")
    _send(items, "b")

    assert _code(cards, "b") == "dispatched"
    assert items.scoped("b").get(KEY) is None
    assert _status(items, "default") == "coding"


@pytest.mark.usefixtures("single")
def test_multi_tenant_off_is_unscoped(cards, items):
    _card(cards, "b")
    _own_item(items, "b")

    _send(items)
    assert (_code(cards, "b"), _status(items, "b")) == ("done", "done")


@pytest.mark.usefixtures("cards", "single")
def test_multi_tenant_off_still_raises_an_integrity_error(items, monkeypatch):
    def fail(_event):
        raise IntegrityError("insert", {}, Exception("duplicate"))

    monkeypatch.setattr(items, "upsert_from_event", fail)
    with pytest.raises(IntegrityError):
        _send(items)

"""#709: with multi-tenant on, a socket without an org binding is the default tenant's."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest
from cfactory import config, upstream_ws
from cfactory.audit import AuditStore
from cfactory.cards import CardCreate, CardStore
from cfactory.models import Service
from cfactory.store import WorkItemStore
from cfactory.upstream_ws import parse_upstream_message
from cfactory.ws import ConnectionManager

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
def test_an_org_bound_socket_still_reaches_its_tenant(cards, items):
    _card(cards, "b")
    _own_item(items, "b")

    _send(items, "b")
    assert (_code(cards, "b"), _status(items, "b")) == ("done", "done")

    # Another binding on the same key writes its own item, never b's (#710).
    assert _send(items, "a", status="failed") is not None
    assert (_status(items, "a"), _status(items, "b")) == ("failed", "done")


@pytest.mark.usefixtures("multi")
def test_an_unbound_socket_reading_a_new_key_first_leaves_the_owner_its_own(cards, items):
    """#710: keys are per tenant, so ``default``'s item does not take b's."""
    _card(cards, "b")

    _send(items, status="coding")
    _send(items, "b")

    assert (_code(cards, "b"), _status(items, "b")) == ("done", "done")
    assert _status(items, "default") == "coding"


def _sent_key(cards, tenant):
    """The upstream answered the dispatch with the key itself, and no task id."""
    cards.scoped(tenant).update_stage_runs(
        "FCT-1", lambda runs: ({**runs, "code": {**runs["code"], "ref": KEY}}, {})
    )


@pytest.mark.usefixtures("multi")
def test_an_unbound_event_of_another_tenants_run_leaves_default_alone(cards, items):
    for tenant in ("default", "b"):
        _card(cards, tenant)
        _sent_key(cards, tenant)
    _own_item(items, "b")

    assert _send(items, task_id="b-task") is not None

    assert (_code(cards, "default"), _code(cards, "b")) == ("dispatched", "dispatched")
    assert items.scoped("default").get(KEY) is None


@pytest.mark.usefixtures("multi")
def test_an_unbound_event_of_defaults_own_run_still_settles_it(cards, items):
    _card(cards, "default")
    _own_item(items, "b")

    _send(items, task_id="ai-default")

    assert _code(cards, "default") == "done"
    assert (_status(items, "default"), _status(items, "b")) == ("done", "coding")


@pytest.mark.usefixtures("multi", "cards")
def test_default_that_had_the_key_first_keeps_every_unbound_event(items):
    _own_item(items, "default")
    _own_item(items, "b")

    _send(items, task_id="a-later-run")

    assert (_status(items, "default"), _status(items, "b")) == ("done", "coding")


@pytest.mark.usefixtures("multi", "cards")
def test_a_task_another_tenant_shows_is_not_defaults_even_if_default_was_first(items):
    _own_item(items, "default")
    _own_item(items, "b")
    _send(items, tenant="b", status="coding", task_id="b-task")

    _send(items, task_id="b-task")

    assert (_status(items, "default"), _status(items, "b")) == ("coding", "coding")


@pytest.mark.usefixtures("single")
def test_multi_tenant_off_is_unscoped(cards, items):
    _card(cards, "b")
    _own_item(items, "b")

    _send(items)
    assert (_code(cards, "b"), _status(items, "b")) == ("done", "done")

"""#684: a write for a card found without a tenant reaches that card's tenant.

Card keys are numbered per tenant, so ``acme`` and ``globex`` both have FCT-1.
"""

# ruff: noqa: F811 - pytest fixtures imported from the issue-poll tests

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from cfactory import card_intake, config, upstream_ws
from cfactory.adapters.base import AdapterItem
from cfactory.audit import AuditStore
from cfactory.cards import CardCreate, CardStore
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from cfactory.models import Service
from cfactory.store import WorkItemStore
from cfactory.ws import ConnectionManager
from test_issue_poll import (  # noqa: F401 - fixtures
    _A_PROJECT,
    _A_TOKEN,
    _configured,
    _issue,
    _poll,
    _repositories,
    host,
    settings,
)

KEY = "task-7"


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def socket(tmp_path, cards, monkeypatch):
    """Deliver one event through the upstream socket with the stores unscoped.

    ``_configured`` patches ``config.get_settings``, so ``handle_message`` reads
    multi-tenant as off and ``apply_status`` gets an unscoped store. A
    real unbound socket is the default tenant's (#709).
    """
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    items = WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")
    audit = AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="test-chain-secret")  # noqa: S106
    monkeypatch.setattr(upstream_ws, "get_settings", config.get_settings)
    monkeypatch.setattr(upstream_ws, "get_cards_store", lambda: cards)
    monkeypatch.setattr(upstream_ws, "get_audit_store", lambda: audit)

    def deliver(status, task_id="ai-globex", service=Service.AIFACTORY):
        raw = json.dumps({"correlation_key": KEY, "task_id": task_id, "status": status})
        asyncio.run(upstream_ws.handle_message(service, raw, items, ConnectionManager()))

    yield deliver
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()


def _card(cards, tenant, *, ref=None, **entry):
    """``tenant``'s FCT-1 on the shared key, its code stage sent as ``ref``."""
    store = cards.scoped(tenant)
    key = store.create(CardCreate(title=tenant, tier="low")).card_key
    assert key == "FCT-1"
    code = {
        "service": "aifactory",
        "status": "dispatched",
        "ref": ref or f"ai-{tenant}",
        "run_id": f"run-{tenant}",
        "dispatched_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        **entry,
    }
    store.update(key, {"correlation_key": KEY})
    store.update_stage_runs(key, lambda runs: ({**runs, "code": code}, {"status": "in_progress"}))


def _state(cards, tenant):
    card = cards.scoped(tenant).get("FCT-1")
    return card.status, card.stage_runs["code"]["status"]


UNTOUCHED = ("in_progress", "dispatched")


@pytest.mark.parametrize(
    ("status", "stage"), [("completed", "done"), ("failed", "failed")], ids=["done", "failed"]
)
def test_an_event_settles_only_the_card_that_sent_it(cards, socket, status, stage):
    _card(cards, "acme")
    _card(cards, "globex")

    socket(status)

    assert _state(cards, "acme") == UNTOUCHED
    assert _state(cards, "globex")[1] == stage


@pytest.mark.parametrize("known_as", ["upstream_id", "listed_id"])
def test_an_event_finds_its_card_by_the_runs_own_id(cards, socket, known_as):
    """The intake answer may name the shared key as the ref (gh-o-r-12)."""
    _card(cards, "acme", ref=KEY, **{known_as: "sess-acme"})
    _card(cards, "globex", ref=KEY, **{known_as: "sess-globex"})

    socket("completed", task_id="sess-globex")

    assert _state(cards, "acme") == UNTOUCHED
    assert _state(cards, "globex")[1] == "done"


def test_the_next_stage_is_sent_from_the_cards_tenant(cards, socket, monkeypatch):
    _card(cards, "acme")
    _card(cards, "globex")
    queued = {"service": "tfactory", "status": "queued", "run_id": "t1"}
    cards.scoped("globex").update_stage_runs("FCT-1", lambda r: ({**r, "test": queued}, {}))
    sent = []

    def dispatch(store, card, stage, **_kwargs):
        sent.append((store.tenant, card.tenant_id, stage.value))
        return {"dispatched": True}

    monkeypatch.setattr(card_intake, "dispatch_stage", dispatch)

    socket("completed")

    assert sent == [("globex", "globex", "test")]


def test_an_event_both_tenants_sent_is_not_guessed(cards, socket, caplog):
    # A repository of the default tenant must not stand in for either card's own.
    default = cards.scoped("default")
    connection = default.create_connection(GitConnectionCreate(provider="github"))
    default.create_repository(connection.id, GitRepositoryCreate(project="o/r"))
    _card(cards, "acme", ref="ai-same")
    _card(cards, "globex", ref="ai-same")

    socket("failed", task_id="ai-same")

    assert _state(cards, "acme") == UNTOUCHED
    assert _state(cards, "globex") == UNTOUCHED
    assert "no card settled" in caplog.text  # refused, not a pick that then wrote nothing


def test_another_tenants_events_settle_nothing(cards, socket):
    _card(cards, "acme")
    _card(cards, "globex")
    for tenant in ("acme", "globex"):
        test = {"service": "tfactory", "status": "dispatched", "ref": f"tf-{tenant}", "run_id": "t"}
        cards.scoped(tenant).update_stage_runs("FCT-1", lambda r, t=test: ({**r, "test": t}, {}))

    socket("completed", task_id="tf-acme", service=Service.TFACTORY)
    socket("completed")

    runs = cards.scoped("globex").get("FCT-1").stage_runs
    assert (runs["code"]["status"], runs["test"]["status"]) == ("done", "dispatched")


def test_a_polled_result_settles_only_the_card_that_sent_it(cards, monkeypatch):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    _card(cards, "acme", listed_id="ai-acme")
    _card(cards, "globex", listed_id="ai-globex")
    listed = AdapterItem(
        service=Service.AIFACTORY,
        task_id="ai-globex",
        correlation_key=KEY,
        status="failed",
        result="failed",
        result_at=datetime.now(UTC).isoformat(),
    )

    card_intake.apply_polled(cards, [listed])

    assert _state(cards, "acme") == UNTOUCHED
    assert _state(cards, "globex") == ("blocked", "failed")


def test_the_issue_poll_writes_only_its_own_tenants_cards(cards, host, settings):
    """The poll loop holds an unscoped store: it is the default tenant's poll."""
    ref = f"{_A_PROJECT}#1"
    _repositories(cards.scoped("default"), [_A_PROJECT], token=_A_TOKEN)
    globex = cards.scoped("globex")
    globex.create(CardCreate(title="theirs", issue_ref=ref))
    cards.scoped("acme").create(CardCreate(title="other"))
    before = globex.get("FCT-1")
    host.for_project(_A_PROJECT).append(_issue(1))

    _poll(cards, settings, host)

    assert globex.get("FCT-1") == before
    assert [c.issue_ref for c in cards.scoped("default").list()] == [ref]

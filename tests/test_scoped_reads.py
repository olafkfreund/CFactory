"""Repository-scoped work-item reads, write-back selection and typed attempts (#583).

Work items are keyed by a globally unique correlation key, so two cards in
different repositories that carry the same key share ONE item. These tests pin
what each card may see of it, which card a completion event settles, and the
typed attempt detail derived from stored events.
"""

from __future__ import annotations

import pytest
from cards_harness import Upstream, build_client
from cfactory import card_intake, config, mcp
from cfactory.audit import AuditStore
from cfactory.auth import reset_keystore
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.models import CompletionEvent
from cfactory.store import WorkItemStore

# Not a credential: the HMAC anchor for the temp audit chain in these tests.
_TEST_HMAC = "scoped-reads-test-hmac"


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def items(tmp_path):
    return WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")


@pytest.fixture
def audit(tmp_path):
    return AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret=_TEST_HMAC)


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture
def client(cards, items, audit, upstream, monkeypatch):
    monkeypatch.setattr(card_intake, "get_settings", lambda: Settings(intake_project_id="proj-1"))
    # MCP resolves its own collaborators (no Depends), so patch the seams it calls.
    monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: cards)
    monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
    monkeypatch.setattr(mcp, "action_transport_dep", upstream.transport)
    monkeypatch.setattr(mcp, "get_store", lambda: items)
    monkeypatch.setenv("CFACTORY_MCP_SECRET", "scoped-secret")
    config.reset_settings()
    return build_client(cards, items, audit, upstream)


@pytest.fixture(autouse=True)
def _restore_keystore():
    yield
    reset_keystore()


# ── step 1: the correlation block on a completion event ───────────────────────


def test_correlation_block_round_trips_through_the_store(items):
    block = {"branch": "feat/x", "pr_number": 12}
    items.upsert_from_event(
        CompletionEvent(
            id="e1",
            correlation_key="k1",
            service="tfactory",
            task_id="t1",
            status="completed",
            correlation=block,
        )
    )
    assert items.get("k1").timeline[0].correlation == block


def test_non_dict_correlation_is_dropped_not_rejected(client, items):
    resp = client.post(
        "/api/events",
        json={
            "id": "e1",
            "correlation_key": "k1",
            "service": "tfactory",
            "task_id": "t1",
            "status": "completed",
            "correlation": [],
        },
    )
    assert resp.status_code == 200, resp.text
    assert items.get("k1").timeline[0].correlation is None

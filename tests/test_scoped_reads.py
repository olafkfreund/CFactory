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
from cfactory.cards import Card, CardCreate, CardStore
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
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


# ── helpers ───────────────────────────────────────────────────────────────────


def _repos(cards: CardStore, *projects: str) -> list[int]:
    """One connection holding ``projects``; the FIRST becomes the tenant default."""
    connection = cards.create_connection(GitConnectionCreate(provider="github"))
    return [
        cards.create_repository(connection.id, GitRepositoryCreate(project=p)).id for p in projects
    ]


def _card(cards: CardStore, title: str, **fields) -> Card:
    """A card with store-only fields (correlation_key, stage_runs, ...) set."""
    card = cards.create(CardCreate(title=title))
    return cards.update(card.card_key, fields) if fields else card


def _run(stage: str, service: str, ref: str, status: str = "dispatched") -> dict:
    return {stage: {"service": service, "status": status, "ref": ref}}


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


# ── step 2: the two card queries ──────────────────────────────────────────────


def test_list_by_correlation_key_orders_and_sees_tombstones_on_request(cards):
    one, two = _repos(cards, "acme/one", "acme/two")
    old = _card(cards, "old", correlation_key="5", repository_id=one)
    new = _card(cards, "new", correlation_key="5", repository_id=two)
    _card(cards, "other key", correlation_key="6", repository_id=one)

    assert [c.card_key for c in cards.list_by_correlation_key("5")] == [old.card_key, new.card_key]

    cards.delete(new.card_key)
    assert [c.card_key for c in cards.list_by_correlation_key("5")] == [old.card_key]
    with_deleted = cards.list_by_correlation_key("5", include_deleted=True)
    assert [c.card_key for c in with_deleted] == [old.card_key, new.card_key]
    # A tombstone keeps what attribution needs.
    assert with_deleted[1].repository_id == two
    assert cards.scoped("other").list_by_correlation_key("5", include_deleted=True) == []


def test_joined_for_repository_filters_by_repository_and_join(cards):
    one, two = _repos(cards, "acme/one", "acme/two")
    in_one = _card(cards, "in one", correlation_key="5", repository_id=one)
    in_two = _card(cards, "in two", correlation_key="5", repository_id=two)
    unassigned = _card(cards, "unassigned", correlation_key="7")
    _card(cards, "not joined", repository_id=one)
    gone = _card(cards, "gone", correlation_key="8", repository_id=one)
    cards.delete(gone.card_key)

    def keys(repository_id: int, *, include_unassigned: bool) -> list[str]:
        found = cards.joined_for_repository(repository_id, include_unassigned=include_unassigned)
        return [c.card_key for c in found]

    assert keys(one, include_unassigned=False) == [in_one.card_key]
    assert keys(one, include_unassigned=True) == [in_one.card_key, unassigned.card_key]
    assert keys(two, include_unassigned=False) == [in_two.card_key]
    assert cards.scoped("other").joined_for_repository(one, include_unassigned=True) == []

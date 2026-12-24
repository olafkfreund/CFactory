"""Repository-scoped work-item reads, write-back selection and typed attempts (#583).

Work items are keyed by a globally unique correlation key, so two cards in
different repositories that carry the same key share ONE item. These tests pin
what each card may see of it, which card a completion event settles, and the
typed attempt detail derived from stored events.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cards_harness import Upstream, build_client
from cfactory import api_deps, card_intake, card_ops, card_scope, config, mcp
from cfactory.audit import AuditStore
from cfactory.auth import reset_keystore
from cfactory.cards import Card, CardCreate, CardStore
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from cfactory.models import CompletionEvent, TokenUsage, WorkerUsage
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
    monkeypatch.setattr(api_deps, "get_cards_store", lambda: cards)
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
    existing = cards.connections()
    connection = (
        existing[0] if existing else cards.create_connection(GitConnectionCreate(provider="github"))
    )
    return [
        cards.create_repository(connection.id, GitRepositoryCreate(project=p)).id for p in projects
    ]


def _card(cards: CardStore, title: str, **fields) -> Card:
    """A card with store-only fields (correlation_key, stage_runs, ...) set."""
    card = cards.create(CardCreate(title=title))
    return cards.update(card.card_key, fields) if fields else card


def _run(stage: str, service: str, ref: str, status: str = "dispatched") -> dict:
    return {stage: {"service": service, "status": status, "ref": ref}}


_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _event(event_id: str, service: str, task_id: str, *, minute: int = 0, **fields):
    """A completion event on key ``"5"`` unless told otherwise, at T0 + minute."""
    fields.setdefault("correlation_key", "5")
    fields.setdefault("status", "completed")
    return CompletionEvent(
        id=event_id,
        service=service,
        task_id=task_id,
        time=_T0 + timedelta(minutes=minute),
        **fields,
    )


def _two_claimants(cards: CardStore) -> tuple[Card, Card]:
    """Two cards on key ``"5"`` in different repositories, each with its own code ref."""
    one, two = _repos(cards, "acme/one", "acme/two")
    first = _card(
        cards,
        "first",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "af-a1"),
    )
    second = _card(
        cards,
        "second",
        correlation_key="5",
        repository_id=two,
        stage_runs=_run("code", "aifactory", "af-b1"),
    )
    return first, second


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


# ── step 3: what one card sees of a shared work item ──────────────────────────


def test_exclusive_key_returns_the_item_unchanged(cards, items):
    (one,) = _repos(cards, "acme/one")
    card = _card(
        cards,
        "only",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("plan", "pfactory", "5"),
    )
    _card(cards, "same repository", correlation_key="5", repository_id=one)
    item, _ = items.upsert_from_event(_event("e1", "pfactory", "5"))

    view, filtered = card_scope.scoped_item(cards, card, item)

    assert view is item
    assert filtered is False


def test_shared_key_keeps_only_owned_events(cards, items):
    first, second = _two_claimants(cards)
    items.upsert_from_event(_event("e1", "aifactory", "a1"))
    item, _ = items.upsert_from_event(_event("e2", "aifactory", "b1", status="failed", minute=1))
    stored = item.model_dump(mode="json")

    view, filtered = card_scope.scoped_item(cards, first, item)
    other, _ = card_scope.scoped_item(cards, second, item)

    assert filtered is True
    assert [e.id for e in view.timeline] == ["e1"]
    assert view.title == "first"
    assert view.aifactory.status == "completed"
    assert [e.id for e in other.timeline] == ["e2"]
    assert other.aifactory.status == "failed"
    assert item.model_dump(mode="json") == stored  # the stored item is never mutated


def test_rebuilt_slice_carries_nothing_of_the_other_run(cards, items):
    first, _second = _two_claimants(cards)
    items.upsert_from_event(_event("e1", "aifactory", "a1", usage=TokenUsage(cost_usd=1.0)))
    theirs = TokenUsage(cost_usd=9.0, workers=[WorkerUsage(worker_id="w1", cost_usd=9.0)])
    item, _ = items.upsert_from_event(_event("e2", "aifactory", "b1", minute=1, usage=theirs))
    assert item.aifactory.workers  # the stored slice did merge the other run

    view, _ = card_scope.scoped_item(cards, first, item)

    assert view.aifactory.task_id == "a1"
    assert view.aifactory.workers == {}
    assert view.aifactory.usage.cost_usd == 1.0


def test_same_ref_in_two_repositories_is_owned_by_nobody(cards, items):
    one, two = _repos(cards, "acme/one", "acme/two")
    run = _run("plan", "pfactory", "5")
    first = _card(cards, "first", correlation_key="5", repository_id=one, stage_runs=run)
    second = _card(cards, "second", correlation_key="5", repository_id=two, stage_runs=run)
    item, _ = items.upsert_from_event(_event("e1", "pfactory", "5"))

    for card in (first, second):
        view, filtered = card_scope.scoped_item(cards, card, item)
        assert filtered is True
        assert view.timeline == []
        assert view.pfactory.status is None


def test_retry_does_not_clear_a_cross_repository_claim(cards, items, client):
    first, second = _two_claimants(cards)
    previous = {"service": "aifactory", "ref": "af-a1", "run_id": "first"}
    second = cards.update(second.card_key, {"stage_runs": {"code": previous}})
    event = _event("before-retry", "aifactory", "a1")
    item, _ = items.upsert_from_event(event)
    assert card_scope.scoped_item(cards, first, item)[0].timeline == []

    retried = card_intake._merge_run(previous, {**previous, "ref": "af-b1", "run_id": "retry"})
    second = cards.update(second.card_key, {"stage_runs": {"code": retried}})

    assert not card_scope.matches_event(second, event)
    assert card_scope.scoped_item(cards, first, item)[0].timeline == []
    _post(client, "after-retry", "aifactory", "a1")
    assert _code_status(cards, first) == "dispatched"


def test_soft_deleted_claimant_still_filters_the_survivor(cards, items):
    first, second = _two_claimants(cards)
    items.upsert_from_event(_event("e1", "aifactory", "a1"))
    item, _ = items.upsert_from_event(_event("e2", "aifactory", "b1", minute=1))
    cards.delete(second.card_key)

    view, filtered = card_scope.scoped_item(cards, first, item)

    assert filtered is True
    assert [e.id for e in view.timeline] == ["e1"]


def test_typed_in_key_without_dispatch_evidence_sees_nothing(cards, items):
    (one,) = _repos(cards, "acme/one")
    card = _card(cards, "typed in", correlation_key="5", repository_id=one)
    item, _ = items.upsert_from_event(_event("e1", "aifactory", "a1"))

    view, filtered = card_scope.scoped_item(cards, card, item)

    assert filtered is True
    assert view.timeline == []
    assert view.created_at is None
    assert view.updated_at is None


def test_a_ref_only_matches_events_of_its_own_service(cards, items):
    first, _second = _two_claimants(cards)
    items.upsert_from_event(_event("e1", "pfactory", "a1"))
    item, _ = items.upsert_from_event(_event("e2", "aifactory", "a1", minute=1))

    view, _ = card_scope.scoped_item(cards, first, item)

    assert [e.id for e in view.timeline] == ["e2"]
    assert view.pfactory.status is None


def test_filtered_timestamps_come_from_owned_events(cards, items):
    first, _second = _two_claimants(cards)
    items.upsert_from_event(_event("e1", "aifactory", "a1", minute=1))
    items.upsert_from_event(_event("e2", "aifactory", "a1", minute=2, status="running"))
    item, _ = items.upsert_from_event(_event("e3", "aifactory", "b1", minute=30))

    view, _ = card_scope.scoped_item(cards, first, item)

    assert view.created_at == _T0 + timedelta(minutes=1)
    assert view.updated_at == _T0 + timedelta(minutes=2)
    assert view.aifactory.status == "running"


def test_scalar_code_event_with_a_worker_payload_feeds_the_slice(cards, items):
    first, _second = _two_claimants(cards)
    event = _event(
        "e1", "aifactory", "a1", status="running", phase="code", worker=WorkerUsage(worker_id="w1")
    )
    item, _ = items.upsert_from_event(event)

    view, _ = card_scope.scoped_item(cards, first, item)

    assert view.aifactory.status == "running"
    assert view.aifactory.phase == "code"


def test_worker_events_never_feed_the_rebuilt_slice(cards, items):
    first, _second = _two_claimants(cards)
    items.upsert_from_event(_event("e1", "aifactory", "a1", status="running"))
    worker = _event(
        "e2", "aifactory", "a1", minute=1, phase="worker", worker=WorkerUsage(worker_id="w1")
    )
    item, _ = items.upsert_from_event(worker)

    view, _ = card_scope.scoped_item(cards, first, item)

    assert [e.id for e in view.timeline] == ["e1", "e2"]
    assert view.aifactory.status == "running"
    assert view.aifactory.phase is None


def test_rebuilt_slice_keeps_the_owned_events_annotations(cards, items):
    first, _second = _two_claimants(cards)
    item, _ = items.upsert_from_event(
        _event("e1", "aifactory", "a1", verification={"achieved_level": "VAL-2"})
    )

    view, _ = card_scope.scoped_item(cards, first, item)

    assert view.aifactory.extra == {"verification": {"achieved_level": "VAL-2"}}


def test_effective_repository_follows_dispatch_resolution(cards):
    assert card_scope.effective_repository_id(cards, _card(cards, "no repositories")) is None

    (one,) = _repos(cards, "acme/one")
    unpinned = _card(cards, "unpinned")
    assert card_scope.effective_repository_id(cards, unpinned) == one

    (two,) = _repos(cards, "acme/two")
    by_id = _card(cards, "by id", repository_id=two)
    by_issue = _card(cards, "by issue", issue_ref="acme/two#7")
    elsewhere = _card(cards, "issue elsewhere", issue_ref="acme/unknown#7")
    dangling = _card(cards, "dangling", repository_id=9999)

    assert card_scope.effective_repository_id(cards, by_id) == two
    assert card_scope.effective_repository_id(cards, by_issue) == two
    # Two repositories: the default no longer says where an unpinned card ran.
    assert card_scope.effective_repository_id(cards, unpinned) is None
    assert card_scope.effective_repository_id(cards, elsewhere) is None
    assert card_scope.effective_repository_id(cards, dangling) is None


# ── step 4: write-back picks the card the event belongs to ────────────────────


def _post(client, event_id: str, service: str, task_id: str, key: str = "5"):
    body = {
        "id": event_id,
        "service": service,
        "task_id": task_id,
        "correlation_key": key,
        "status": "completed",
        "time": _T0.isoformat(),
    }
    assert client.post("/api/events", json=body).status_code == 200


def _code_status(cards: CardStore, card: Card) -> str | None:
    return (cards.get(card.card_key).stage_runs.get("code") or {}).get("status")


def test_event_settles_only_the_card_whose_ref_matches(cards, client):
    older, newer = _two_claimants(cards)  # refs af-a1 (older) and af-b1 (newer)

    _post(client, "w1", "aifactory", "b1")

    assert _code_status(cards, newer) != "dispatched"
    assert _code_status(cards, older) == "dispatched"


def test_event_matching_no_card_in_different_repositories_changes_nothing(cards, client):
    older, newer = _two_claimants(cards)

    _post(client, "w2", "aifactory", "zzz")

    assert _code_status(cards, older) == "dispatched"
    assert _code_status(cards, newer) == "dispatched"


def test_same_ref_in_two_repositories_settles_neither(cards, client):
    one, two = _repos(cards, "acme/one", "acme/two")
    a = _card(
        cards,
        "a",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "5"),
    )
    b = _card(
        cards,
        "b",
        correlation_key="5",
        repository_id=two,
        stage_runs=_run("code", "aifactory", "5"),
    )

    _post(client, "w3", "aifactory", "5")

    assert _code_status(cards, a) == "dispatched"
    assert _code_status(cards, b) == "dispatched"


def test_same_repository_without_a_ref_match_settles_the_oldest(cards, client):
    (one,) = _repos(cards, "acme/one")
    a = _card(
        cards,
        "a",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "5"),
    )
    b = _card(
        cards,
        "b",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "5"),
    )

    _post(client, "w4", "aifactory", "other")

    assert _code_status(cards, a) != "dispatched"
    assert _code_status(cards, b) == "dispatched"


def test_deleted_claimant_elsewhere_blocks_an_unmatched_event(cards, client):
    one, two = _repos(cards, "acme/one", "acme/two")
    live = _card(
        cards,
        "live",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "x"),
    )
    gone = _card(
        cards,
        "gone",
        correlation_key="5",
        repository_id=two,
        stage_runs=_run("code", "aifactory", "y"),
    )
    cards.delete(gone.card_key)

    _post(client, "w5", "aifactory", "other")

    assert _code_status(cards, live) == "dispatched"


def test_deleted_claimant_that_also_matches_blocks_the_live_card(cards, client):
    one, two = _repos(cards, "acme/one", "acme/two")
    live = _card(
        cards,
        "live",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "t1"),
    )
    gone = _card(
        cards,
        "gone",
        correlation_key="5",
        repository_id=two,
        stage_runs=_run("code", "aifactory", "t1"),
    )
    cards.delete(gone.card_key)

    _post(client, "w6", "aifactory", "t1")

    assert _code_status(cards, live) == "dispatched"


def test_ref_of_another_service_does_not_match(cards):
    (one,) = _repos(cards, "acme/one")
    card = _card(
        cards,
        "c",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "t9"),
    )

    assert card_scope.matches_event(card, _event("m1", "pfactory", "t9")) is False


# ── step 5: typed attempts ────────────────────────────────────────────────────


def test_attempts_of_an_empty_item_are_three_empty_lists(items):
    item, _ = items.upsert_from_event(_event("a0", "pfactory", "p1", phase="x"))
    assert card_scope.attempts(item.model_copy(update={"timeline": []}))["code"] == []
    assert set(card_scope.attempts(item)) == {"plan", "code", "test"}


def test_attempt_reads_status_branch_pr_and_tests(items):
    traceability = [
        {"status": "passed", "tests": ["t1", "t2", "t1"]},
        {"status": "failed", "tests": ["t9", "t3"]},
        "junk",
    ]
    items.upsert_from_event(
        _event(
            "a1",
            "tfactory",
            "t-1",
            status="failed",
            verification={"traceability": traceability},
            correlation={"branch": "feat/x", "pr_number": 12},
        )
    )
    item, _ = items.upsert_from_event(_event("a2", "tfactory", "t-1", minute=1, status="passed"))

    (attempt,) = card_scope.attempts(item)["test"]

    assert attempt.status == "passed"
    assert attempt.observed_at == _T0 + timedelta(minutes=1)
    assert (attempt.branch, attempt.pr_ref) == ("feat/x", "12")
    assert (attempt.tests_passed, attempt.tests_failed) == (2, 2)
    assert attempt.failing_tests == ["t3", "t9"]


def test_attempt_plan_findings_and_pending_approval(items):
    review = {"lenses": [{"lens": "risk", "findings": [{"id": 1}, "bad"]}, "bad"]}
    item, _ = items.upsert_from_event(
        _event("a3", "pfactory", "p-1", status="human_review", review=review)
    )

    (attempt,) = card_scope.attempts(item)["plan"]

    assert attempt.plan_findings == [{"lens": "risk", "id": 1}]
    assert attempt.approval_pending is True


def test_an_empty_review_on_an_event_beats_the_slice(items):
    items.upsert_from_event(
        _event("a6", "pfactory", "p-2", review={"lenses": [{"findings": [{}]}]})
    )
    item, _ = items.upsert_from_event(_event("a7", "pfactory", "p-2", minute=1, review={}))

    (attempt,) = card_scope.attempts(item)["plan"]

    assert attempt.plan_findings == []


def test_attempt_ignores_malformed_blocks(items):
    item, _ = items.upsert_from_event(
        _event("a4", "aifactory", "c-1", correlation={"branch": [], "pr_number": {}})
    )

    (attempt,) = card_scope.attempts(item)["code"]

    assert (attempt.branch, attempt.pr_ref) == (None, None)
    assert attempt.tests_passed is None and attempt.failing_tests == []


def test_scalar_code_event_with_a_worker_appears_as_an_attempt(items):
    item, _ = items.upsert_from_event(
        _event("a5", "aifactory", "c-2", phase="code", worker=WorkerUsage(worker_id="w1"))
    )

    assert [a.task_id for a in card_scope.attempts(item)["code"]] == ["c-2"]


# ── step 6: scoped reads over MCP ─────────────────────────────────────────────


def _mcp(client, name: str, tenant: str = "a", **arguments) -> dict:
    resp = client.post(
        "/mcp",
        headers={"Authorization": "Bearer scoped-secret", "X-Tenant-Id": tenant},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def _miss(card_key: str, rid: int) -> dict:
    return {"error": f"no work item for card '{card_key}' in repository {rid}"}


def test_scoped_reads_show_each_card_only_its_own_run(cards, items, client):
    first, second = _two_claimants(cards)
    items.upsert_from_event(_event("m1", "aifactory", "a1", title="shared"))
    items.upsert_from_event(_event("m2", "aifactory", "b1", minute=1))

    for card, own in ((first, "a1"), (second, "b1")):
        rid = card.repository_id
        item = _mcp(client, "cfactory_get_workitem", repository_id=rid, card_key=card.card_key)
        assert [e["task_id"] for e in item["timeline"]] == [own]
        assert item["title"] == card.title
        assert (item["filtered"], item["card_key"], item["repository_id"]) == (
            True,
            card.card_key,
            rid,
        )
        assert [a["task_id"] for a in item["attempts"]["code"]] == [own]
        line = _mcp(client, "cfactory_get_timeline", repository_id=rid, card_key=card.card_key)
        assert line["event_count"] == 1 and line["filtered"] is True


def test_every_miss_reads_the_same(cards, items, client):
    first, second = _two_claimants(cards)
    bare = _card(cards, "no key", repository_id=first.repository_id)
    keyed = _card(cards, "no item", correlation_key="9", repository_id=first.repository_id)
    items.upsert_from_event(_event("m3", "aifactory", "a1"))
    rid = first.repository_id

    for key, repo in (
        (first.card_key, second.repository_id),  # wrong repository
        ("FCT-999", rid),  # unknown card
        (bare.card_key, rid),  # no correlation key
        (keyed.card_key, rid),  # no work item
    ):
        assert _mcp(client, "cfactory_get_workitem", repository_id=repo, card_key=key) == _miss(
            key, repo
        )
        assert _mcp(client, "cfactory_get_timeline", repository_id=repo, card_key=key) == _miss(
            key, repo
        )


def test_unpinned_card_needs_the_only_repository(cards, items, client):
    (one,) = _repos(cards, "acme/one")
    card = _card(cards, "loose", correlation_key="5", stage_runs=_run("code", "aifactory", "5"))
    items.upsert_from_event(_event("m4", "aifactory", "5"))

    ok = _mcp(client, "cfactory_get_workitem", repository_id=one, card_key=card.card_key)
    assert ok["filtered"] is False

    (two,) = _repos(cards, "acme/two")
    for rid in (one, two):
        assert _mcp(
            client, "cfactory_get_workitem", repository_id=rid, card_key=card.card_key
        ) == _miss(card.card_key, rid)


def test_half_specified_arguments_get_the_pairing_error(cards, client):
    (one,) = _repos(cards, "acme/one")
    expected = {"error": "pass repository_id and card_key together, or correlation_key alone"}

    assert _mcp(client, "cfactory_get_workitem", repository_id=one) == expected
    assert _mcp(client, "cfactory_get_timeline", card_key="FCT-1") == expected


def test_unscoped_call_keeps_its_shape(items, client):
    items.upsert_from_event(_event("m5", "aifactory", "a1"))

    got = _mcp(client, "cfactory_get_workitem", correlation_key="5")

    assert set(got) == {
        "correlation_key",
        "title",
        "pfactory",
        "aifactory",
        "tfactory",
        "timeline",
        "created_at",
        "updated_at",
    }


def test_anomalies_and_rollups_exclude_the_other_repository(cards, items, client):
    one, two = _repos(cards, "acme/one", "acme/two")
    _card(
        cards,
        "ok",
        correlation_key="1",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "1"),
    )
    _card(
        cards,
        "bad",
        correlation_key="2",
        repository_id=two,
        stage_runs=_run("code", "aifactory", "2"),
    )
    items.upsert_from_event(_event("m6", "aifactory", "1", correlation_key="1"))
    items.upsert_from_event(_event("m7", "aifactory", "2", correlation_key="2", status="failed"))

    mine = _mcp(client, "cfactory_get_anomalies", repository_id=one)
    theirs = _mcp(client, "cfactory_get_anomalies", repository_id=two)
    assert mine["count"] == 0 and mine["repository_id"] == one
    assert theirs["count"] >= 1
    assert _mcp(client, "cfactory_get_rollups", repository_id=one)["total_work_items"] == 1
    assert _mcp(client, "cfactory_get_rollups")["total_work_items"] == 2


@pytest.mark.parametrize("tool", ["workitem", "timeline", "anomalies", "rollups"])
def test_scoped_reads_stay_inside_the_callers_tenant(cards, items, client, monkeypatch, tool):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    mine = cards.scoped("a")
    (one,) = _repos(mine, "acme/one")
    card = _card(
        mine,
        "mine",
        correlation_key="5",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "t1"),
    )
    items.scoped("b").upsert_from_event(_event("m8", "aifactory", "t1", status="failed"))

    name = f"cfactory_get_{tool}"
    metric = {"anomalies": "count", "rollups": "total_work_items"}.get(tool)
    if metric:
        assert _mcp(client, name, repository_id=one)[metric] == 0
    else:
        assert _mcp(client, name, repository_id=one, card_key=card.card_key) == _miss(
            card.card_key, one
        )

    own = _card(
        mine,
        "owned",
        correlation_key="6",
        repository_id=one,
        stage_runs=_run("code", "aifactory", "t2"),
    )
    items.scoped("a").upsert_from_event(
        _event("m11", "aifactory", "t2", correlation_key="6", status="failed")
    )
    if metric:
        assert _mcp(client, name, repository_id=one)[metric] == 1
    else:
        assert (
            _mcp(client, name, repository_id=one, card_key=own.card_key)["correlation_key"] == "6"
        )


def test_card_pinned_by_issue_ref_is_readable_only_under_that_repository(cards, items, client):
    one, two = _repos(cards, "acme/one", "acme/two")
    card = _card(cards, "by ref", correlation_key="5", issue_ref="acme/two#7")
    items.upsert_from_event(_event("m9", "aifactory", "5"))

    assert _mcp(
        client, "cfactory_get_workitem", repository_id=one, card_key=card.card_key
    ) == _miss(card.card_key, one)
    assert _mcp(client, "cfactory_get_workitem", repository_id=two, card_key=card.card_key)[
        "card_key"
    ]


def test_two_cards_on_one_item_count_it_once(cards, items, client):
    (one,) = _repos(cards, "acme/one")
    for title in ("a", "b"):
        _card(
            cards,
            title,
            correlation_key="3",
            repository_id=one,
            stage_runs=_run("code", "aifactory", "3"),
        )
    items.upsert_from_event(_event("m10", "aifactory", "3", correlation_key="3", status="failed"))

    assert _mcp(client, "cfactory_get_rollups", repository_id=one)["total_work_items"] == 1
    assert _mcp(client, "cfactory_get_anomalies", repository_id=one)["count"] == 1


def test_repository_aggregates_combine_owned_events_on_a_shared_key(cards, items, client):
    one, two = _repos(cards, "acme/one", "acme/two")
    for repo, stage, service, ref in (
        (one, "plan", "pfactory", "plan-own"),
        (one, "test", "tfactory", "test-own"),
        (one, "test", "tfactory", "test-own"),
        (two, "code", "aifactory", "code-foreign"),
    ):
        _card(
            cards,
            ref,
            correlation_key="5",
            repository_id=repo,
            stage_runs=_run(stage, service, ref),
        )
    items.upsert_from_event(_event("plan", "pfactory", "plan-own"))
    items.upsert_from_event(_event("test", "tfactory", "test-own", minute=1, status="failed"))
    items.upsert_from_event(_event("code", "aifactory", "code-foreign", minute=2, status="failed"))

    rollup = _mcp(client, "cfactory_get_rollups", repository_id=one)
    assert rollup["total_work_items"] == 1
    assert rollup["total_events"] == 2
    assert rollup["by_stage"] == {"plan": 1, "code": 0, "test": 1}
    (failure,) = _mcp(client, "cfactory_get_anomalies", repository_id=one)["anomalies"]
    assert failure["detail"] == "test stage status='failed'"


# ── #662: re-key during write-back, and aggregates off the event loop ──────────


def test_a_card_re_keyed_before_the_settle_is_left_alone(cards, items, monkeypatch):
    card = _card(cards, "moved", correlation_key="5", stage_runs=_run("code", "aifactory", "a1"))
    item, _ = items.upsert_from_event(_event("m20", "aifactory", "a1", status="failed"))
    _rekey_before(monkeypatch, cards, card, card_scope, "scoped_item")

    card_intake.apply_status(cards, item)

    after = cards.get(card.card_key)
    assert after.correlation_key == "6"
    assert after.status == card.status
    assert after.stage_runs == card.stage_runs


def test_a_re_keyed_card_gets_no_final_status(cards, items, monkeypatch):
    """Nothing to settle or advance: the final status write is the only one left."""
    runs = _run("code", "aifactory", "a1", "done")
    card = _card(cards, "moved", correlation_key="5", stage_runs=runs)
    item, _ = items.upsert_from_event(_event("m23", "aifactory", "a1", status="failed"))
    _rekey_before(monkeypatch, cards, card, card_intake, "_advance")

    card_intake.apply_status(cards, item)

    assert cards.get(card.card_key).status == card.status


def test_a_re_keyed_card_is_not_blocked_for_a_failed_stage(cards):
    """``_advance`` alone, on a card read before the re-key: no status write follows it."""
    runs = _run("code", "aifactory", "a1", "failed")
    card = _card(cards, "moved", correlation_key="5", status="in_progress", stage_runs=runs)
    cards.update(card.card_key, {"correlation_key": "6"})

    card_intake._advance(cards, card, settings=None, transport=None, on_dispatch=None)

    assert cards.get(card.card_key).status == "in_progress"


@pytest.mark.parametrize(
    ("tool", "function"),
    [
        ("cfactory_get_rollups", "compute_rollups"),
        ("cfactory_get_anomalies", "detect_anomalies"),
    ],
)
def test_aggregate_tools_run_off_the_event_loop(client, monkeypatch, tool, function):
    real = getattr(mcp, function)
    on_loop: list[bool] = []

    def probe(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(*args, **kwargs)

    monkeypatch.setattr(mcp, function, probe)
    _mcp(client, tool)

    assert on_loop == [False]


def _rekey_before(monkeypatch, cards, card, module, name):
    real = getattr(module, name)

    def rekey_first(*args, **kwargs):
        cards.update(card.card_key, {"correlation_key": "6"})
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, rekey_first)


def _with_queued_test(cards: CardStore) -> Card:
    """Code in flight and a test stage queued, so a passed code event dispatches it."""
    runs = _run("code", "aifactory", "a1")
    runs["test"] = {"service": "tfactory", "status": "queued", "run_id": "r-test"}
    return _card(cards, "next", correlation_key="5", tier="hard", stage_runs=runs)


@pytest.mark.usefixtures("client")
def test_a_re_key_stops_a_sequence_with_nothing_to_settle(cards, items, upstream, monkeypatch):
    """Code already done, so only ``apply_status``'s own stop keeps the send back."""
    runs = _run("code", "aifactory", "a1", "done")
    runs["test"] = {"service": "tfactory", "status": "queued", "run_id": "r-test"}
    card = _card(cards, "next", correlation_key="5", tier="hard", stage_runs=runs)
    item, _ = items.upsert_from_event(_event("m24", "aifactory", "a1"))
    _rekey_before(monkeypatch, cards, card, card_scope, "scoped_item")

    assert card_intake.apply_status(cards, item, transport=upstream.transport()) is None
    assert upstream.paths == []


@pytest.mark.usefixtures("client")  # the intake project setting
@pytest.mark.parametrize(
    "seam",
    [(card_scope, "scoped_item"), (card_intake, "_advance"), (card_intake, "dispatch_stage")],
)
def test_a_re_keyed_card_gets_no_next_stage(cards, items, upstream, monkeypatch, seam):
    card = _with_queued_test(cards)
    item, _ = items.upsert_from_event(_event("m21", "aifactory", "a1"))
    _rekey_before(monkeypatch, cards, card, *seam)

    result = card_intake.apply_status(cards, item, transport=upstream.transport())

    after = cards.get(card.card_key)
    assert upstream.paths == []
    assert after.status == card.status
    assert after.stage_runs["test"] == card.stage_runs["test"]
    if seam[1] == "scoped_item":
        assert result is None


def _rekey_during_send(cards, card, upstream, key: str) -> httpx.MockTransport:
    send = upstream.transport().handler

    def rekey_then_send(request):
        cards.update(card.card_key, {"correlation_key": key})
        return send(request)

    return httpx.MockTransport(rekey_then_send)


def _audited_keys(audit) -> list[str]:
    return [e.correlation_key for e in audit.list() if e.kind == "dispatch_card"]


@pytest.mark.usefixtures("client")
def test_a_re_key_during_the_send_is_not_undone(cards, items, upstream, audit):
    """The stage was sent, so it is recorded; answer and audit name the new key (#662)."""
    card = _with_queued_test(cards)
    item, _ = items.upsert_from_event(_event("m22", "aifactory", "a1"))
    answers: list[dict] = []

    def on_dispatch(card_key, result):
        answers.append(result)
        card_ops.record_dispatch(card_ops.AuditContext(audit, "test"), card_key, result)

    card_intake.apply_status(
        cards,
        item,
        transport=_rekey_during_send(cards, card, upstream, "6"),
        on_dispatch=on_dispatch,
    )

    after = cards.get(card.card_key)
    assert after.correlation_key == "6"
    assert after.stage_runs["test"]["status"] == "dispatched"
    assert [a["correlation_key"] for a in answers] == ["6"]
    assert _audited_keys(audit) == ["6"]


@pytest.mark.usefixtures("client")
def test_a_key_set_by_hand_during_a_first_send_is_kept(cards, upstream, audit):
    """The card had no key when it was claimed; the row has one when it is written."""
    card = _card(cards, "fresh", tier="hard")
    assert card.correlation_key is None

    result = card_intake.dispatch_stage(
        cards,
        card,
        card_intake.Stage.CODE,
        settings=Settings(intake_project_id="proj-1"),
        transport=_rekey_during_send(cards, card, upstream, "by-hand"),
    )
    card_ops.record_dispatch(card_ops.AuditContext(audit, "test"), card.card_key, result)

    assert cards.get(card.card_key).correlation_key == "by-hand"
    assert result["correlation_key"] == "by-hand"
    assert _audited_keys(audit) == ["by-hand"]

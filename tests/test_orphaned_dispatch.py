"""A send whose dispatch record was lost leaves its upstream id in the audit trail (#669)."""

from itertools import count

import httpx
import pytest
from cfactory import card_intake, card_ops
from cfactory.audit import AuditStore
from cfactory.cards import CardCreate, CardStore
from cfactory.config import Settings

_TEST_HMAC = "test-hmac-secret-for-orphaned-dispatch"


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def audit(tmp_path):
    return AuditStore(f"sqlite:///{tmp_path / 'cards.db'}", hmac_secret=_TEST_HMAC)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(card_intake, "get_settings", lambda: Settings(intake_project_id="proj-1"))


@pytest.fixture(autouse=True)
def _claims_lapse_at_once(monkeypatch):
    """Two sends of one stage reach upstream only after a claim lapsed (#713)."""
    monkeypatch.setattr(card_intake, "_STOP_RELAY_GRACE_S", 0)


def _run(cards, audit, key, during, ids=None, body=None, stage="code"):  # noqa: PLR0913
    """Run one stage; ``during`` happens while its request is upstream."""
    ids = ids or count(1)
    pending = [during]

    def handler(_request):
        task_id = f"proj-1:{next(ids):03d}"  # numbered as the upstream receives them
        if pending:
            pending.pop()()
        answer = body or {"task_id": task_id, "spec_id": task_id[-3:]}
        return httpx.Response(201, json=answer)

    transport = httpx.MockTransport(handler)
    ctx = card_ops.AuditContext(audit, "tester", endpoint="/api/cards")

    def call():
        return card_ops.run_card_stage(cards, ctx, key, stage, transport=transport)

    return call


def _orphans(audit):
    return [e.correlation_key for e in audit.list() if e.kind == "orphaned_dispatch"]


@pytest.mark.parametrize("queued", [False, True])
def test_the_losing_send_leaves_its_upstream_id(cards, audit, queued):
    key = cards.create(CardCreate(title="Two senders", tier="low")).card_key
    if queued:  # the second sender arrives after the first one's claim lapsed
        card_intake._write_runs(
            cards, cards.get(key), {"code": {"run_id": "q1", "status": "queued"}}
        )
    calls = []
    call = _run(cards, audit, key, lambda: calls.append(call()))

    lost = call()["stage"]

    assert calls[0]["stage"]["dispatched"] is True
    assert "orphaned_upstream_id" not in calls[0]["stage"]
    assert lost["dispatched"] is False
    assert lost["orphaned_upstream_id"] == "proj-1:001"
    assert cards.get(key).stage_runs["code"]["upstream_id"] == "proj-1:002"
    assert _orphans(audit) == ["proj-1:001"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (None, "proj-1:001"),
        # No task id in the answer: the correlation ref, cut to the column's 128.
        ({"correlation_key": "k" * 200}, "k" * 200),
    ],
)
def test_a_card_deleted_during_the_send_leaves_the_upstream_id(cards, audit, body, expected):
    key = cards.create(CardCreate(title="Deleted", tier="low")).card_key

    result = _run(cards, audit, key, lambda: cards.delete(key), body=body)()

    assert result["stage"]["orphaned_upstream_id"] == expected
    assert _orphans(audit) == [expected[:128]]
    entry = next(e for e in audit.list() if e.kind == "orphaned_dispatch")
    assert entry.endpoint.endswith(f"/{key}") and entry.ok is False


def test_an_id_only_an_earlier_attempt_holds_is_an_orphan(cards, audit):
    # TFactory answers every TEST send of a card with the card key as the task id.
    key = cards.create(CardCreate(title="Retried", tier="low")).card_key
    cards.update(key, {"correlation_key": "proj-1:001"})
    earlier = {"run_id": "t0", "status": "failed", "upstream_id": key, "listed_id": key}
    failed = {**earlier, "run_id": "t1", "history": [earlier]}
    card_intake._write_runs(
        cards,
        cards.get(key),
        {"code": {"run_id": "c1", "status": "done"}, "test": failed},
    )

    call = _run(cards, audit, key, lambda: cards.delete(key), body={"task_id": key}, stage="test")
    result = call()

    assert result["stage"]["orphaned_upstream_id"] == key
    assert _orphans(audit) == [key]


@pytest.mark.parametrize(("winner", "orphans"), [("tf-b", ["tf-a:{key}"]), ("tf-a", [])])
def test_the_same_id_in_another_project_is_an_orphan(cards, audit, winner, orphans):
    # The card's project changed between two TEST sends: one id, two tasks.
    key = cards.create(CardCreate(title="Moved", tier="low")).card_key
    cards.update(key, {"correlation_key": "proj-1:001"})
    card_intake._write_runs(cards, cards.get(key), {"code": {"run_id": "c1", "status": "done"}})
    body = {"task_id": key, "workspace_project_id": "tf-a"}

    def other_send_wins():
        body["workspace_project_id"] = winner
        call()
        body["workspace_project_id"] = "tf-a"

    call = _run(cards, audit, key, other_send_wins, body=body, stage="test")
    lost = call()["stage"]

    assert lost["dispatched"] is False
    assert cards.get(key).stage_runs["test"]["upstream_project"] == winner
    assert _orphans(audit) == [o.format(key=key) for o in orphans]
    assert lost.get("orphaned_upstream_id") == (orphans[0].format(key=key) if orphans else None)


@pytest.mark.parametrize("status", ["dispatched", "done", "stopping"])
def test_an_id_the_record_already_holds_is_not_an_orphan(cards, audit, status):
    key = cards.create(CardCreate(title="Deduplicated", tier="low")).card_key

    def other_send_wins():
        call()
        cards.update_stage_runs(
            key, lambda runs: ({**runs, "code": {**runs["code"], "status": status}}, {})
        )

    call = _run(cards, audit, key, other_send_wins, ids=iter([1, 1]))

    lost = call()["stage"]

    assert cards.get(key).stage_runs["code"]["status"] == status
    assert lost["dispatched"] is False
    assert "orphaned_upstream_id" not in lost
    assert _orphans(audit) == []


def test_the_entry_names_the_agent_that_was_asked_for(cards, audit):
    key = cards.create(CardCreate(title="With an agent", tier="low")).card_key

    def handler(_request):
        cards.delete(key)
        return httpx.Response(201, json={"task_id": "proj-1:001", "agent": "codex"})

    ctx = card_ops.AuditContext(audit, "tester", endpoint="/api/cards")
    card_ops.run_card_stage(
        cards, ctx, key, "code", transport=httpx.MockTransport(handler), agent="codex"
    )

    entry = next(e for e in audit.list() if e.kind == "orphaned_dispatch")
    assert entry.endpoint.endswith(f"/{key}?agent=codex")

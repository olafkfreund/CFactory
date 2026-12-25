"""#715: a session the card never sent does not move a card whose plan is finished."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

import pytest
from cfactory.cards import CardCreate
from cfactory.models import CompletionEvent
from test_card_pfactory_event import _envelope, _send
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    items,
    upstream,
)

KEY = "owner/repo#7"  # PFactory's key once an epic exists: shared by every session on it


def _session(upstream, sid):
    upstream.canned = False
    upstream.body = {"session_id": sid, "correlation_key": KEY, "status": "ingested"}


def _event(client, sid, status, phase="review"):
    _send(client, sid, status=status, phase=phase, key=KEY)


def _planned(client, upstream, status="emitted") -> str:
    """A card whose only stage, plan, has ended."""
    _session(upstream, "001-a")
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "plan")
    _event(client, "001-a", status, "emit")
    return key


@pytest.mark.parametrize("status", ["failed", "rejected"])
def test_an_unknown_session_leaves_a_done_plan(client, cards, items, upstream, status):
    key = _planned(client, upstream)

    _event(client, "999-unknown", status)

    assert _entry(cards, key, "plan")["status"] == "done"
    assert cards.get(key).status == "in_progress"
    # The live work item still follows the key's stream.
    assert items.get(KEY).pfactory.status == status


@pytest.mark.parametrize("status", ["emitted", "ingested"])
def test_an_unknown_session_does_not_unblock_a_failed_plan(client, cards, upstream, status):
    key = _planned(client, upstream, status="failed")
    assert cards.get(key).status == "blocked"

    _event(client, "999-unknown", status, "emit")

    assert cards.get(key).status == "blocked"


def test_a_heartbeat_after_a_foreign_event_keeps_the_status(client, cards, upstream):
    """The foreign session stays in the work item: a later event must not pick it up."""
    key = _planned(client, upstream)
    _event(client, "999-unknown", "failed")

    beat = _envelope("001-a", status="running", phase="worker_progress", key=KEY)
    resp = client.post("/api/events", json=beat | {"worker": {"worker_id": "w"}})
    assert resp.status_code == 200, resp.text

    assert cards.get(key).status == "in_progress"


def test_an_unknown_session_leaves_a_done_plan_while_code_waits(client, cards, upstream):
    _session(upstream, "001-a")
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    upstream.body = {"task_id": "task-7"}
    _event(client, "001-a", "emitted", "emit")
    assert _entry(cards, key, "code")["status"] == "dispatched"

    _event(client, "999-unknown", "failed")

    assert cards.get(key).status == "in_progress"


def test_an_unknown_session_still_settles_and_advances_the_rest(client, cards, items, upstream):
    _session(upstream, "001-a")
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    upstream.body = {"task_id": "task-7"}
    _event(client, "001-a", "emitted", "emit")
    # The build's end reached the work item, but not yet the card's record.
    end = _envelope("task-7", status="done", key=KEY) | {"service": "aifactory"}
    items.upsert_from_event(CompletionEvent(**end))
    upstream.body = {"task_id": "verify-1"}

    _event(client, "999-unknown", "failed")

    assert _entry(cards, key, "code")["status"] == "done"
    assert _entry(cards, key, "test")["status"] == "dispatched"
    assert cards.get(key).status != "blocked"


def test_an_earlier_sessions_late_event_leaves_a_done_plan(client, cards, upstream):
    key = _planned(client, upstream, status="failed")
    _session(upstream, "002-a")
    act(client, key, "plan")
    _event(client, "002-a", "emitted", "emit")
    assert cards.get(key).status == "in_progress"

    _event(client, "001-a", "failed")

    assert cards.get(key).status == "in_progress"


def test_an_event_with_no_session_id_leaves_a_done_plan(client, cards, upstream):
    key = _planned(client, upstream)

    _event(client, "", "failed")

    assert cards.get(key).status == "in_progress"


def test_an_attempt_with_no_session_id_ignores_an_earlier_session(client, cards, upstream):
    key = _planned(client, upstream, status="failed")
    upstream.body = {"correlation_key": KEY, "status": "ingested"}  # no session_id
    act(client, key, "plan")
    _event(client, "002-a", "emitted", "emit")
    entry = _entry(cards, key, "plan")
    assert entry["status"] == "done"
    assert not entry.get("upstream_id") and not entry.get("listed_id")

    for sid in ("001-a", ""):
        _event(client, sid, "failed")

        assert cards.get(key).status == "in_progress"


def test_the_plans_own_later_event_still_shows(client, cards, upstream):
    key = _planned(client, upstream)

    _event(client, "001-a", "failed")

    assert cards.get(key).status == "blocked"


def test_a_plan_started_outside_cfactory_still_mirrors(client, cards):
    cards.create(CardCreate(title="t", card_key="outside", correlation_key=KEY))
    code = {"service": "aifactory", "status": "dispatched", "ref": KEY}
    cards.update_stage_runs("outside", lambda _runs: ({"code": code}, {}))

    _event(client, "999-unknown", "failed")

    assert cards.get("outside").status == "blocked"


@pytest.mark.parametrize("sid", ["999-unknown", ""])
@pytest.mark.parametrize("ended", ["emitted", "failed"])  # plan done, plan failed
def test_a_hand_move_survives_an_unknown_session(client, cards, upstream, ended, sid):
    key = _planned(client, upstream, status=ended)
    assert client.patch(f"/api/cards/{key}", json={"status": "backlog"}).status_code == 200

    _event(client, sid, "failed")

    assert cards.get(key).status == "backlog"

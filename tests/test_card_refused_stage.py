"""#689: a card with a refused stage stays ``blocked`` on events and on polls."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

import pytest
from cfactory import card_intake
from cfactory.card_intake import Stage
from cfactory.models import WorkItem
from test_card_poll_settle import (  # noqa: F401 — fixtures
    _af,
    _listing,
    _no_grace,
    _planned,
    _running,
    poll,
    upstream,
)
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    complete,
    items,
)


def _refuse(upstream):
    upstream.status_code = 503


def _accept(upstream):
    upstream.status_code = 200


def _state(cards, key, stage):
    return _entry(cards, key, stage)["status"], cards.get(key).status


def _refused_test(client, upstream) -> str:
    """A ``run`` card: plan and code done, TFactory refused the test stage."""
    key = _running(client)
    complete(client, "pfactory", "ev-plan")
    _refuse(upstream)
    complete(client, "aifactory", "ev-code")
    return key


def test_a_refused_test_stage_blocks_on_the_first_event_and_after(client, cards, upstream):
    key = _refused_test(client, upstream)
    assert _state(cards, key, "test") == ("failed", "blocked")

    complete(client, "aifactory", "ev-code-again")

    assert _state(cards, key, "test") == ("failed", "blocked")


def test_a_refused_test_stage_blocks_on_a_poll(client, cards, upstream, poll):
    key = _running(client)
    complete(client, "pfactory", "ev-plan")
    _refuse(upstream)

    poll(_af("done"))
    assert _state(cards, key, "test") == ("failed", "blocked")
    poll(_af("done"))
    assert _state(cards, key, "test") == ("failed", "blocked")


@pytest.mark.parametrize("stage", ["plan", "code"])
def test_a_refused_earlier_stage_keeps_the_card_blocked(client, cards, upstream, stage):
    key = _card(client, tier="hard")["card_key"]
    if stage == "plan":
        act(client, key, "plan")
        complete(client, "pfactory", "ev-plan", status="failed")
        _refuse(upstream)
        act(client, key, "plan")
        complete(client, "pfactory", "ev-late")
    else:
        act(client, key, "run")
        _refuse(upstream)
        complete(client, "pfactory", "ev-plan")
        complete(client, "pfactory", "ev-plan-again")

    assert _state(cards, key, stage) == ("failed", "blocked")


def test_running_an_earlier_stage_by_hand_keeps_the_card_blocked(client, cards, upstream):
    key = _card(client, tier="low")["card_key"]
    _refuse(upstream)
    act(client, key, "code")
    _accept(upstream)

    act(client, key, "plan")

    assert _entry(cards, key, "plan")["status"] == "dispatched"
    assert _state(cards, key, "code") == ("failed", "blocked")


def test_sending_the_refused_stage_again_unblocks_the_card(client, cards, upstream):
    key = _refused_test(client, upstream)
    _accept(upstream)

    act(client, key, "test")
    assert _state(cards, key, "test") == ("dispatched", "in_progress")
    complete(client, "tfactory", "ev-test")

    assert _state(cards, key, "test") == ("done", "done")


def test_a_refused_plan_that_was_built_past_does_not_block(client, cards, upstream):
    key = _card(client, tier="low")["card_key"]
    _refuse(upstream)
    act(client, key, "plan")
    _accept(upstream)
    act(client, key, "code")

    complete(client, "aifactory", "ev-code")

    assert _state(cards, key, "code") == ("done", "done")


def test_a_refused_plan_with_a_stage_still_queued_keeps_the_card_blocked(client, cards, upstream):
    key = _card(client, tier="hard")["card_key"]
    _refuse(upstream)
    act(client, key, "run")
    _accept(upstream)
    act(client, key, "code")

    complete(client, "aifactory", "ev-code")

    assert _state(cards, key, "code") == ("done", "blocked")
    assert _entry(cards, key, "test")["status"] == "queued"


def test_a_card_moved_by_hand_is_blocked_again_by_the_next_event(client, cards, upstream):
    key = _refused_test(client, upstream)
    cards.update(key, {"status": "done"})

    complete(client, "aifactory", "ev-code-again")

    assert _state(cards, key, "test") == ("failed", "blocked")


@pytest.mark.parametrize(("status", "card"), [("running", "in_progress"), ("completed", "done")])
def test_a_send_with_a_lost_answer_follows_the_report(client, cards, upstream, status, card):
    key = _refused_test(client, upstream)  # any non-2xx leaves the same record

    complete(client, "tfactory", "ev-test", status=status)

    # The record stays ``failed``: only the card follows the work item.
    assert _state(cards, key, "test") == ("failed", card)


def test_a_worker_sub_event_is_not_a_report(client, cards, upstream):
    key = _refused_test(client, upstream)
    event = {"id": "ev-worker", "correlation_key": "task-7", "service": "tfactory"}
    event |= {"task_id": "task-7", "status": "running", "phase": "worker"}
    event["worker"] = {"worker_id": "w1"}

    assert client.post("/api/events", json=event).status_code == 200

    assert _state(cards, key, "test") == ("failed", "blocked")


def test_a_refused_second_send_is_not_cleared_by_the_first_ones_report(client, cards, upstream):
    key = _running(client)
    complete(client, "pfactory", "ev-plan")
    complete(client, "aifactory", "ev-code")
    complete(client, "tfactory", "ev-test", status="failed")
    _refuse(upstream)
    act(client, key, "test")

    complete(client, "tfactory", "ev-test-late")

    assert _state(cards, key, "test") == ("failed", "blocked")


def test_a_failed_run_the_upstream_recovers_still_closes_the_card(client, cards, upstream):  # noqa: ARG001
    key = _running(client)
    complete(client, "pfactory", "ev-plan")
    complete(client, "aifactory", "ev-code")
    complete(client, "tfactory", "ev-test", status="failed")
    act(client, key, "test")
    complete(client, "tfactory", "ev-test-2", status="failed")

    complete(client, "tfactory", "ev-test-recovered")

    assert _state(cards, key, "test") == ("failed", "done")


def test_a_lost_answer_on_the_first_stage_stays_blocked(client, cards, upstream):
    key = _card(client, tier="low")["card_key"]
    _refuse(upstream)
    act(client, key, "code")

    complete(client, "aifactory", "ev-code")  # no correlation key: it finds no card

    assert _state(cards, key, "code") == ("failed", "blocked")


def test_a_lost_answer_on_a_key_of_several_repositories_stays_blocked(client, cards, upstream):
    key = _refused_test(client, upstream)
    _accept(upstream)
    _running(client)  # a second card on task-7, neither in a verifiable repository

    complete(client, "tfactory", "ev-test")

    assert _state(cards, key, "test") == ("failed", "blocked")


def test_a_refused_stop_does_not_close_a_card_with_a_refused_stage(client, cards, upstream):
    key = _running(client)
    _refuse(upstream)
    act(client, key, "code")
    stopped = {"status": "stopped", "ended": "completed", "stop_relay_at": "then"}
    _rewrite(cards, key, "plan", stopped)
    _rewrite(cards, key, "test", {"status": None})

    card_intake._release_stop(
        cards,
        cards.get(key),
        Stage.PLAN,
        _entry(cards, key, "plan"),
        {"status": "dispatched"},
    )

    assert _state(cards, key, "plan") == ("done", "blocked")


def _rewrite(cards, key, stage, fields):
    def mutate(runs):
        runs[stage] = {**runs.get(stage, {}), **fields}
        return runs, {}

    cards.update_stage_runs(key, mutate)


def _meanwhile(monkeypatch, write):
    """Run ``write`` after the advance: between the status read and the status write."""
    real = card_intake._advance

    def advance(*args, **kwargs):
        card = real(*args, **kwargs)
        write()
        return card

    monkeypatch.setattr(card_intake, "_advance", advance)


def test_a_stage_queued_while_an_event_is_handled_keeps_the_card_open(
    client,
    cards,
    upstream,  # noqa: ARG001
    monkeypatch,
):
    key = _card(client, tier="low")["card_key"]
    act(client, key, "code")
    _meanwhile(monkeypatch, lambda: _rewrite(cards, key, "test", {"status": "queued"}))

    complete(client, "aifactory", "ev-code")

    assert cards.get(key).status == "in_progress"


def test_a_retry_while_an_event_is_handled_writes_no_empty_status(
    client, cards, upstream, monkeypatch
):
    key = _running(client)
    _refuse(upstream)
    act(client, key, "code")
    cards.update(key, {"status": "in_progress"})
    _meanwhile(monkeypatch, lambda: _rewrite(cards, key, "code", {"status": "dispatched"}))

    card_intake.apply_status(cards, WorkItem(correlation_key="task-7"))

    assert cards.get(key).status == "in_progress"

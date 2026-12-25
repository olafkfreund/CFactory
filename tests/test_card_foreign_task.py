"""#737: an event from a task the card never sent does not move the card."""

# ruff: noqa: F811 — pytest fixtures imported from the card tests

from __future__ import annotations

import pytest
from cfactory import card_intake
from test_card_poll_settle import (  # noqa: F401 — fixtures
    TF_PROJECT,
    _running,
    _state,
    _testing,
    upstream,
)
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _coded,
    _entry,
    _relay_done,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    complete,
    items,
    mark,
    stop,
)

STOP_PATH = "/api/tasks/task-7/stop"


def _event(client, service, status="failed", task_id="task-8", event_id="ev-other", **extra):
    body = {
        "id": event_id,
        "correlation_key": "task-7",
        "service": service,
        "task_id": task_id,
        "status": status,
        **extra,
    }
    resp = client.post("/api/events", json=body)
    assert resp.status_code == 200, resp.text


def _coding(client) -> str:
    key = _card(client)["card_key"]
    act(client, key, "code")
    return key


@pytest.mark.parametrize("status", ["failed", "stuck", "completed"])
def test_another_task_does_not_move_a_build_in_flight(client, cards, upstream, status):
    key = _coding(client)

    _event(client, "aifactory", status)

    assert _state(cards, key, "code") == ("dispatched", "in_progress")
    assert len(upstream.calls) == 1

    _event(client, "aifactory", task_id="task-7", event_id="ev-own")
    assert _state(cards, key, "code") == ("failed", "blocked")


@pytest.mark.parametrize("other", [{}, {"task_id": "task-7", "project_id": "other-project"}])
def test_another_task_does_not_move_a_test_in_flight(client, cards, other):
    key = _testing(client, cards)

    _event(client, "tfactory", **other)

    assert _state(cards, key) == ("dispatched", "in_progress")

    _event(client, "tfactory", task_id="task-7", event_id="ev-own", project_id=TF_PROJECT)
    assert _state(cards, key) == ("failed", "blocked")


def test_another_task_leaves_the_plan_in_flight(client, cards):
    key = _running(client)

    _event(client, "pfactory")

    assert _state(cards, key, "plan") == ("dispatched", "in_progress")


@pytest.mark.parametrize("status", ["failed", "coding"])
def test_another_task_does_not_move_a_finished_build(client, cards, status):
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")
    before = cards.get(key).status

    _event(client, "aifactory", status)

    assert _state(cards, key, "code") == ("done", before)


def test_another_task_does_not_end_a_stop(client, cards):
    key = _coding(client)

    def stopping(runs):
        runs["code"]["status"] = "stopping"
        return runs, {}

    cards.update_stage_runs(key, stopping)

    _event(client, "aifactory")

    assert _state(cards, key, "code")[0] == "stopping"


def test_an_attempt_without_a_task_id_behaves_as_before(client, cards):
    key = _coding(client)

    def forget(runs):
        for name in ("upstream_id", "listed_id"):
            runs["code"][name] = None
        return runs, {}

    cards.update_stage_runs(key, forget)
    _event(client, "aifactory")

    assert _state(cards, key, "code") == ("failed", "blocked")


def test_a_task_that_finished_before_it_was_recorded_still_settles(client, cards, upstream):
    """Its event lands while the send is in flight; a later event of the key settles it."""
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")

    class Calls(list):
        def append(self, call):
            super().append(call)
            _event(client, "tfactory", task_id="task-7", project_id=TF_PROJECT)

    upstream.calls = Calls(upstream.calls)
    act(client, key, "test")
    assert _state(cards, key)[0] == "dispatched"

    complete(client, "aifactory", "ev-after")

    assert _state(cards, key) == ("failed", "blocked")


def test_another_task_does_not_unblock_a_failed_build(client, cards):
    key = _coding(client)
    _event(client, "aifactory", task_id="task-7", event_id="ev-own")

    _event(client, "aifactory", "completed")

    assert _state(cards, key, "code") == ("failed", "blocked")


def test_a_re_run_does_not_take_another_tasks_result(client, cards):
    key = _coding(client)

    def reran(runs):
        runs["code"]["reran"] = True
        return runs, {}

    cards.update_stage_runs(key, reran)
    # The re-run itself has reported, so only the id tells the next report apart.
    _event(client, "aifactory", "coding", task_id="task-7", event_id="ev-own")
    _event(client, "aifactory")

    assert _state(cards, key, "code") == ("dispatched", "in_progress")


def test_another_project_does_not_move_a_test_on_a_shared_key(client, cards):
    """Two claimants: the card sees a rebuilt slice, which must keep the project."""
    key = _testing(client, cards)
    other = _card(client)["card_key"]
    cards.update_stage_runs(other, lambda runs: (runs, {"correlation_key": "task-7"}))

    _event(client, "tfactory", task_id="task-7", project_id="other-project")

    assert _state(cards, key) == ("dispatched", "in_progress")

    _event(client, "tfactory", task_id="task-7", event_id="ev-own", project_id=TF_PROJECT)
    assert _state(cards, key) == ("failed", "blocked")


def test_another_task_does_not_lift_a_failed_test(client, cards):
    key = _testing(client, cards)
    _event(client, "tfactory", task_id="task-7", event_id="ev-own", project_id=TF_PROJECT)

    _event(client, "tfactory", "completed")

    assert _state(cards, key) == ("failed", "blocked")


def test_the_listed_id_is_the_cards_own_too(client, cards):
    key = _coding(client)

    def listed(runs):
        runs["code"].update(upstream_id=None, listed_id="task-7")
        return runs, {}

    cards.update_stage_runs(key, listed)
    _event(client, "aifactory")
    assert _state(cards, key, "code") == ("dispatched", "in_progress")

    _event(client, "aifactory", task_id="task-7", event_id="ev-own")
    assert _state(cards, key, "code") == ("failed", "blocked")


def _waiting(client, cards, upstream) -> str:
    """A finished build whose queued test nothing has sent: a late result was taken."""
    key = _card(client)["card_key"]
    act(client, key, "run")
    complete(client, "pfactory", "ev-plan")
    upstream.fail_at(STOP_PATH, 503)
    stop(client, key, _entry(cards, key))
    complete(client, "aifactory", "ev-code-late")
    _relay_done(cards, key)
    assert mark(client, cards, key, "code")["outcome"] == "ended"
    assert _state(cards, key) == ("queued", "in_progress")
    return key


@pytest.mark.parametrize("service", ["aifactory", "tfactory"])
@pytest.mark.parametrize("status", ["failed", "completed"])
def test_another_task_does_not_start_a_queued_test(client, cards, upstream, service, status):
    key = _waiting(client, cards, upstream)

    _event(client, service, status)

    assert _state(cards, key) == ("queued", "in_progress")


def test_a_foreign_failed_test_does_not_block_the_running_build_later(client, cards):
    # The failure stays in the shared slice; the build's next report reads it again.
    key = _card(client)["card_key"]
    act(client, key, "run")
    complete(client, "pfactory", "ev-plan")
    assert _state(cards, key, "code") == ("dispatched", "in_progress")
    assert _state(cards, key) == ("queued", "in_progress")

    _event(client, "tfactory")
    _event(client, "aifactory", "coding", task_id="task-7", event_id="ev-own")

    assert _state(cards, key, "code") == ("dispatched", "in_progress")
    assert _state(cards, key) == ("queued", "in_progress")


@pytest.mark.parametrize("task_id", ["task-7", ""])
def test_the_builds_own_report_still_starts_the_queued_test(client, cards, upstream, task_id):
    key = _waiting(client, cards, upstream)

    complete(client, "aifactory", "ev-own", task_id=task_id)

    assert _state(cards, key)[0] == "dispatched"


def test_another_task_does_not_block_a_failed_test_again(client, cards):
    key = _testing(client, cards)
    _event(client, "tfactory", task_id="task-7", event_id="ev-own", project_id=TF_PROJECT)
    cards.update(key, {"status": "backlog"})  # a person moved it

    _event(client, "tfactory", event_id="ev-other-test")
    _event(client, "aifactory")

    assert _state(cards, key) == ("failed", "backlog")


def test_another_task_does_not_end_a_marked_run(client, cards):
    key = _coding(client)

    def marked(runs):
        runs["code"].update(status="stopped", marked_ended=True)
        return runs, {}

    cards.update_stage_runs(key, marked)

    _event(client, "aifactory")
    assert not _entry(cards, key, "code").get("ended")

    _event(client, "aifactory", task_id="task-7", event_id="ev-own")
    assert _entry(cards, key, "code")["ended"] == "failed"


def test_a_blank_project_is_the_cards_own(client, cards):
    key = _testing(client, cards)

    _event(client, "tfactory", task_id="task-7", project_id="")

    assert _state(cards, key) == ("failed", "blocked")


def test_a_lost_send_of_a_queued_test_still_goes_on_a_later_report(client, cards, upstream):
    """Claimed, so it may have reached TFactory: the report is read and the claim has lapsed."""
    key = _waiting(client, cards, upstream)

    def lost(runs):
        runs["test"]["claimed_at"] = "2000-01-01T00:00:00+00:00"
        return runs, {}

    cards.update_stage_runs(key, lost)
    _event(client, "tfactory", task_id="task-7", event_id="ev-own", project_id=TF_PROJECT)

    assert _state(cards, key)[0] == "dispatched"


BEAT = {"phase": "worker", "worker": {"worker_id": "w1"}}


def test_another_tasks_heartbeat_does_not_start_a_queued_test(client, cards, upstream):
    """A heartbeat leaves the slice's ids standing, so the event's own are read."""
    key = _waiting(client, cards, upstream)

    _event(client, "aifactory", "running", **BEAT)

    assert _state(cards, key) == ("queued", "in_progress")


def test_another_tasks_heartbeat_does_not_block_a_moved_card_again(client, cards):
    key = _coding(client)
    _event(client, "aifactory", task_id="task-7", event_id="ev-own")
    cards.update(key, {"status": "backlog"})  # a person moved it

    _event(client, "aifactory", "running", **BEAT)

    assert _state(cards, key, "code") == ("failed", "backlog")


@pytest.mark.parametrize("sent", [{"pressed": True}, {"claimed_at": "2026-12-25T00:00:00Z"}])
def test_a_report_after_a_press_or_a_claim_can_be_the_cards(sent):
    assert card_intake._still_waits({"status": "queued"})
    assert not card_intake._still_waits({"status": "queued", **sent})

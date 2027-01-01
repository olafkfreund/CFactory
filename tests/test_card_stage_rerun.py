"""A stopped plan or test stage can be moved on from CFactory (#700)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from cfactory import card_intake
from cfactory.adapters.base import AdapterItem
from cfactory.card_intake import Stage
from cfactory.models import Service
from test_card_stage_actions import (  # noqa: F401 - fixtures
    PLAN_DOOR,
    _card,
    _entry,
    _relay_done,
    _restore_keystore,
    _test_dispatched,
    act,
    audit,
    cards,
    client,
    complete,
    items,
    mark,
    stop,
    upstream,
)

SESSION = "/api/plan/sessions/task-7"
DISCARD = f"{SESSION}/discard"
INGEST = "/api/specs/ingest"
RECOVERED = {"success": True, "data": {"recovered": True, "autoRestarted": True}}


def _planned(client, cards) -> str:
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "plan")
    return key


def test_stopping_a_plan_discards_the_pfactory_session(client, cards, audit, upstream):
    key = _planned(client, cards)

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert (answer["outcome"], answer["reason"]) == ("stopped", None)
    assert upstream.paths == [PLAN_DOOR, SESSION, DISCARD]
    assert upstream.payload_for(DISCARD)["actor"] == "cfactory"
    (entry,) = (r for r in audit.list() if r.kind == "stop_card_stage")
    assert entry.ok
    _relay_done(cards, key, "plan")
    assert act(client, key, "plan").json()["stage"]["dispatched"] is True


def test_a_plan_stuck_stopping_from_before_can_be_stopped_now(client, cards, upstream):
    key = _planned(client, cards)
    old = {
        **_entry(cards, key, "plan"),
        "status": "stopping",
        "stop_relay_at": "2020-01-01T00:00:00+00:00",
    }
    cards.update(key, {"stage_runs": {"plan": old}})

    assert stop(client, key, _entry(cards, key, "plan"), "plan")["outcome"] == "stopped"


def test_a_plan_pfactory_is_working_on_is_not_stopped(client, cards, upstream):
    key = _planned(client, cards)
    upstream.overrides[DISCARD] = (409, {"detail": "session is already being processed; retry"})

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert _entry(cards, key, "plan")["status"] == "dispatched"


@pytest.mark.parametrize("found", ["approved", "emitted"])
def test_an_accepted_plan_is_never_discarded(client, cards, upstream, found):
    key = _planned(client, cards)
    upstream.overrides[SESSION] = (200, {"status": found})

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert DISCARD not in upstream.paths


@pytest.mark.parametrize("where", [SESSION, DISCARD])
def test_a_plan_stop_without_an_answer_stays_stopping(client, cards, upstream, where):
    key = _planned(client, cards)
    upstream.fail_at(where, 503)

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")
    assert _entry(cards, key, "plan")["status"] == "stopping"


def _marked(client, cards, upstream) -> str:
    """A test stage marked ended, whose workspace TFactory still holds."""
    upstream.overrides[INGEST] = (200, {"task_id": "spec", "workspace_project_id": "FCT"})
    key, entry = _test_dispatched(client, cards)
    upstream.fail_at("/api/tasks/FCT:spec/stop", 404)
    stop(client, key, entry, "test")
    _relay_done(cards, key, "test")
    assert mark(client, cards, key)["outcome"] == "stopped"
    _relay_done(cards, key, "test")
    upstream.overrides[INGEST] = (409, {"detail": "spec already exists"})
    return key


RECOVER_PATH = "/api/tasks/FCT:spec/recover"
TEST_STOP = "/api/tasks/FCT:spec/stop"


def test_a_marked_test_is_sent_again_with_tfactorys_recover(client, cards, upstream):
    key = _marked(client, cards, upstream)
    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)

    stage = act(client, key, "test").json()["stage"]

    assert stage["dispatched"] is True and stage["reran"] is True
    entry = _entry(cards, key, "test")
    assert (entry["status"], entry["upstream_id"], entry["upstream_project"]) == (
        "dispatched",
        "spec",
        "FCT",
    )
    assert "spec and source are those of that run" in entry["detail"]
    assert entry["run_id"] != entry["history"][0]["run_id"]


def test_a_live_run_tfactory_will_not_recover_stays_refused_and_is_retried_later(
    client, cards, upstream
):
    key = _marked(client, cards, upstream)
    upstream.overrides[RECOVER_PATH] = (409, {"detail": "Task is already active"})

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    entry = _entry(cards, key, "test")
    assert entry["status"] == "failed" and "Task is already active" in entry["detail"]

    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)
    assert act(client, key, "test").json()["stage"]["dispatched"] is True


@pytest.mark.parametrize(
    "answer",
    [
        {"success": True, "data": {"recovered": True, "autoRestarted": False}},
        {"success": True, "data": {"task_id": "FCT:spec"}},
    ],
)
def test_a_recover_that_started_nothing_is_not_a_dispatch(client, cards, upstream, answer):
    key = _marked(client, cards, upstream)
    upstream.overrides[RECOVER_PATH] = (200, answer)

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    assert _entry(cards, key, "test")["status"] == "failed"


def test_changed_criteria_are_not_answered_by_an_old_run(client, cards, upstream):
    key = _marked(client, cards, upstream)
    cards.update(key, {"acceptance_criteria": ["AC#2: it also flies"]})

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    assert RECOVER_PATH not in upstream.paths


def test_a_409_with_no_stopped_attempt_is_not_recovered(client, cards, upstream):
    upstream.overrides[INGEST] = (409, {"detail": "spec already exists"})
    key, _ = _test_dispatched(client, cards)

    assert _entry(cards, key, "test")["status"] == "failed"
    assert not any(p.endswith("/recover") for p in upstream.paths)


def _report(client, event_id: str, status: str = "completed", **extra) -> None:
    """A TFactory event of the re-run task, which keeps the old task id."""
    body = {"id": event_id, "correlation_key": "task-7", "service": "tfactory"}
    body |= {"task_id": "spec", "status": status}
    if status == "completed":  # TFactory's result carries its verdict (#779)
        body["outcome"] = "success"
    body |= extra
    assert client.post("/api/events", json=body).status_code == 200


def _rerunning(client, cards, upstream) -> str:
    """A re-run sent after the marked run reported ``failed`` late."""
    key = _marked(client, cards, upstream)
    _report(client, "ev-late", "failed")
    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)
    act(client, key, "test")
    return key


def test_the_old_runs_result_does_not_settle_the_re_run(client, cards, upstream):
    key = _rerunning(client, cards, upstream)

    complete(client, "aifactory", "ev-code-again")  # any other event for the card
    assert _entry(cards, key, "test")["status"] == "dispatched"
    assert cards.get(key).status == "in_progress"

    _report(client, "ev-rerun")
    entry = _entry(cards, key, "test")
    assert entry["status"] == "done"
    assert "spec and source are those of that run" in entry["detail"]


def test_a_worker_heartbeat_does_not_settle_the_re_run(client, cards, upstream):
    key = _rerunning(client, cards, upstream)

    _report(client, "ev-beat", "running", phase="worker", worker={"worker_id": "w1"})

    assert _entry(cards, key, "test")["status"] == "dispatched"


def test_a_re_run_that_failed_can_be_run_again(client, cards, upstream):
    key = _rerunning(client, cards, upstream)
    _report(client, "ev-rerun", "failed")
    _relay_done(cards, key, "test")

    assert act(client, key, "test").json()["stage"]["dispatched"] is True


def test_a_test_is_not_re_run_on_the_source_from_before_a_rebuild(client, cards, upstream):
    key = _marked(client, cards, upstream)
    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)
    runs = cards.get(key).stage_runs  # the code run is sent again after a failure
    cards.update(key, {"stage_runs": {**runs, "code": {**runs["code"], "status": "failed"}}})
    assert act(client, key, "code").json()["stage"]["dispatched"] is True
    complete(client, "aifactory", "ev-code2")

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    assert RECOVER_PATH not in upstream.paths
    assert "start this test in TFactory" in _entry(cards, key, "test")["detail"]
    assert "delete it and press Test again" in _entry(cards, key, "test")["detail"]


@pytest.mark.parametrize(
    "change",
    [
        {"status": "failed", "marked_ended": None},
        {"repository_id": 999},
        {"upstream_project": None},
    ],
    ids=["not stopped or marked", "another repository", "no project named"],
)
def test_only_a_stopped_attempt_of_the_same_repository_is_recovered(
    client, cards, upstream, change
):
    key = _marked(client, cards, upstream)
    runs = cards.get(key).stage_runs
    cards.update(key, {"stage_runs": {**runs, "test": {**runs["test"], **change}}})

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    assert not [p for p in upstream.paths if p.endswith("/recover")]


def test_tfactorys_reason_for_not_starting_the_planner_is_kept(client, cards, upstream):
    key = _marked(client, cards, upstream)
    data = {"recovered": True, "autoRestarted": False, "autoRestartError": "no model login"}
    upstream.overrides[RECOVER_PATH] = (200, {"success": True, "data": data})

    act(client, key, "test")

    assert "no model login" in _entry(cards, key, "test")["detail"]


def test_a_discarded_sessions_late_event_does_not_fail_the_new_plan(client, cards, upstream):
    key = _planned(client, cards)
    stop(client, key, _entry(cards, key, "plan"), "plan")
    _relay_done(cards, key, "plan")
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "task-8", "status": "ingested"})
    assert act(client, key, "plan").json()["stage"]["dispatched"] is True

    complete(client, "pfactory", "ev-old", status="failed")  # the old session

    assert _entry(cards, key, "plan")["status"] == "dispatched"
    assert cards.get(key).status == "in_progress"


@pytest.mark.parametrize("before_fix", [False, True], ids=["stored", "listed only"])
def test_an_old_sessions_event_is_skipped_where_the_card_owns_the_whole_key(
    client, cards, upstream, before_fix
):
    """A stage sent under the card's key makes its item unfiltered (card_scope), so
    the old session's event reaches the slice; ``_stale`` has to skip it."""
    key = _planned(client, cards)
    if before_fix:
        old = {**_entry(cards, key, "plan"), "upstream_id": None}
        cards.update(key, {"stage_runs": {"plan": old}})
    stop(client, key, _entry(cards, key, "plan"), "plan")
    _relay_done(cards, key, "plan")
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "task-8", "status": "ingested"})
    act(client, key, "plan")
    earlier_code = {"service": "aifactory", "status": "done", "ref": "task-7"}
    runs = cards.get(key).stage_runs
    cards.update(key, {"stage_runs": {**runs, "code": earlier_code}})

    complete(client, "pfactory", "ev-old", status="failed")

    assert _entry(cards, key, "plan")["status"] == "dispatched"
    assert cards.get(key).status == "in_progress"


def test_a_plan_keeps_the_session_id_pfactory_answers(client, cards, upstream):
    key = _planned(client, cards)

    assert _entry(cards, key, "plan")["upstream_id"] == "task-7"


@pytest.mark.parametrize("listed", ["task-7", None], ids=["listed", "only ref"])
def test_a_plan_sent_before_the_fix(client, cards, upstream, listed):
    """It has no ``upstream_id``; ``listed_id`` or, before #673, ``ref`` holds the session."""
    key = _planned(client, cards)
    old = {**_entry(cards, key, "plan"), "upstream_id": None, "listed_id": listed}
    cards.update(key, {"stage_runs": {"plan": old}})

    assert stop(client, key, _entry(cards, key, "plan"), "plan")["outcome"] == "stopped"
    assert DISCARD in upstream.paths
    _relay_done(cards, key, "plan")
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "task-8", "status": "ingested"})
    act(client, key, "plan")
    complete(client, "pfactory", "ev-old", status="failed")
    assert _entry(cards, key, "plan")["status"] == "dispatched"


@pytest.mark.parametrize(
    "body", [["approved"], {}, {"status": None}, {"status": " "}, {"data": {"status": "approved"}}]
)
def test_a_session_whose_status_cannot_be_read_is_not_discarded(client, cards, upstream, body):
    key = _planned(client, cards)
    upstream.overrides[SESSION] = (200, body)

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert answer["reason"] == "upstream_unconfirmed"
    assert DISCARD not in upstream.paths
    assert _entry(cards, key, "plan")["status"] == "stopping"


@pytest.mark.parametrize(
    ("spec_sha", "said"), [("kept", False), (None, True)], ids=["recorded", "not recorded"]
)
def test_a_re_run_says_when_a_change_of_text_was_not_recorded(
    client, cards, upstream, spec_sha, said
):
    key = _marked(client, cards, upstream)
    if spec_sha is None:
        runs = cards.get(key).stage_runs
        test = {k: v for k, v in runs["test"].items() if k != "spec_sha"}
        cards.update(key, {"stage_runs": {**runs, "test": test}})
    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)
    act(client, key, "test")

    assert ("was not recorded" in _entry(cards, key, "test")["detail"]) is said


def _assert_says_rerun(cards, key: str) -> None:
    entry = _entry(cards, key, "test")
    assert entry["reran"] is True
    assert entry["detail"].count("spec and source are those of that run") == 1


@pytest.mark.parametrize("status", ["done", "failed"])
def test_a_re_runs_result_keeps_the_note(client, cards, upstream, status):
    key = _rerunning(client, cards, upstream)
    _report(client, "ev-rerun", "completed" if status == "done" else "failed")

    assert _entry(cards, key, "test")["status"] == status
    _assert_says_rerun(cards, key)


def test_a_stopped_re_run_keeps_the_note(client, cards, upstream):
    key = _rerunning(client, cards, upstream)
    del upstream.overrides[TEST_STOP]  # ``_marked`` left it answering 404

    assert stop(client, key, _entry(cards, key, "test"), "test")["outcome"] == "stopped"

    _assert_says_rerun(cards, key)


def test_a_refused_stop_of_a_re_run_keeps_the_note(client, cards, upstream):
    key = _rerunning(client, cards, upstream)
    upstream.overrides[TEST_STOP] = (409, {"detail": "busy"})

    assert stop(client, key, _entry(cards, key, "test"), "test")["outcome"] == "refused"

    assert _entry(cards, key, "test")["status"] == "dispatched"
    _assert_says_rerun(cards, key)


def test_a_verdict_arriving_during_a_refused_stop_keeps_the_note(client, cards):
    """:func:`_release_stop` writes the verdict a completion event left meanwhile."""
    key = _card(client, tier="hard")["card_key"]
    entry = {"run_id": "r1", "status": "stopped", "ended": "completed", "reran": True}
    cards.update(key, {"stage_runs": {"test": entry}})

    card_intake._release_stop(cards, cards.get(key), Stage.TEST, entry, {"status": "dispatched"})

    assert _entry(cards, key, "test")["status"] == "done"
    _assert_says_rerun(cards, key)


def test_a_marked_re_run_keeps_the_note(client, cards, upstream):
    key = _rerunning(client, cards, upstream)
    upstream.overrides[TEST_STOP] = (503, {"detail": "down"})
    stop(client, key, _entry(cards, key, "test"), "test")
    aged = {**_entry(cards, key, "test"), "stop_requested_at": "2020-01-01T00:00:00+00:00"}
    aged["stop_relay_at"] = "2020-01-01T00:00:00+00:00"
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, "test": aged}})

    assert mark(client, cards, key)["outcome"] == "stopped"

    assert _entry(cards, key, "test")["marked_ended"] is True
    _assert_says_rerun(cards, key)


def test_a_late_result_a_person_takes_keeps_the_note(client, cards, upstream):
    key = _rerunning(client, cards, upstream)
    upstream.overrides[TEST_STOP] = (503, {"detail": "down"})
    stop(client, key, _entry(cards, key, "test"), "test")
    _report(client, "ev-late-rerun", "completed")
    assert _entry(cards, key, "test")["ended"] == "completed"
    _relay_done(cards, key, "test")

    assert mark(client, cards, key)["outcome"] == "ended"

    assert _entry(cards, key, "test")["status"] == "done"
    _assert_says_rerun(cards, key)


def test_a_failed_read_that_names_a_status_discards_nothing(client, cards, upstream):
    key = _planned(client, cards)
    upstream.overrides[SESSION] = (503, {"status": "unavailable"})

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert answer["reason"] == "upstream_unconfirmed"
    assert DISCARD not in upstream.paths


@pytest.mark.parametrize(
    "other",
    [{"service": "aifactory"}, {"task_id": "another"}, {"project_id": "OTHER"}],
    ids=["another service", "another task", "another project"],
)
def test_only_the_re_runs_own_report_settles_it(client, cards, upstream, other):
    key = _rerunning(client, cards, upstream)

    _report(client, "ev-other", **other)

    assert _entry(cards, key, "test")["status"] == "dispatched"


def test_a_report_from_before_the_re_run_does_not_settle_it(client, cards, upstream):
    key = _marked(client, cards, upstream)
    _report(client, "ev-old-run", "failed")
    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)
    act(client, key, "test")

    complete(client, "aifactory", "ev-code-again")

    assert _entry(cards, key, "test")["status"] == "dispatched"


def test_a_poll_settles_the_re_run(client, cards, upstream, monkeypatch):
    """A listed result is already checked for freshness, so ``_stale`` is not asked."""
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _rerunning(client, cards, upstream)
    listed = AdapterItem(
        service=Service.TFACTORY,
        task_id="spec",
        correlation_key="task-7",
        listed_project="FCT",
        result="completed",
        result_at="2999-01-01T00:00:00+00:00",
    )

    for _ in range(2):  # a polled result has to stand before it is taken
        card_intake.apply_polled(cards, [listed])

    assert _entry(cards, key, "test")["status"] == "done"

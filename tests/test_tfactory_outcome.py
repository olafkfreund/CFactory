"""#716: TFactory's ``outcome`` decides whether a finished verify counts as done."""

# ruff: noqa: F811 — pytest fixtures imported from the card tests

from __future__ import annotations

import json

import pytest
from cfactory.actions import propose_reject_review
from cfactory.adapters.tfactory import TFactoryAdapter
from cfactory.models import CompletionEvent, Service, ServiceState
from cfactory.status_taxonomy import TESTS_REJECTED
from cfactory.upstream_ws import parse_upstream_message
from test_card_poll_settle import (  # noqa: F401 — fixtures
    TF_PROJECT,
    _listing,
    _no_grace,
    _state,
    _testing,
    poll,
    upstream,
)
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    items,
)

REASON = "product_failed: 7 generated tests failed against the product"


def _send(client, status="triaged", event_id="ev-test", **extra):
    body = {
        "id": event_id,
        "correlation_key": "task-7",
        "service": "tfactory",
        "task_id": "task-7",
        "status": status,
        **extra,
    }
    resp = client.post("/api/events", json=body)
    assert resp.status_code == 200, resp.text


def _row(outcome=None, status="triaged", at="2030-01-01T00:00:00+00:00"):
    extra = {} if outcome is None else {"outcome": outcome}
    return _listing(
        TFactoryAdapter,
        spec_id="task-7",
        project_id=TF_PROJECT,
        status=status,
        updated_at=at,
        **extra,
    )


@pytest.mark.parametrize(
    ("status", "outcome", "expected"),
    [
        ("triaged", None, "triaged"),
        ("triaged", "success", "triaged"),
        ("triaged", "failure", "verify_failed"),
        ("triaged", "something_new", "verify_failed"),
        ("triaged", 7, "verify_failed"),
        ("triaged", "", "verify_failed"),
        ("triaged", "human_review", "verify_failed_attention"),
        ("triaged_empty", "empty", "verify_failed_empty"),
        ("generated_empty", "failure", "verify_failed"),
        ("triager_failed", "failure", "triager_failed"),
        ("stuck", "failure", "stuck"),
        ("generating", "failure", "generating"),
    ],
)
def test_the_event_status_follows_the_outcome(status, outcome, expected):
    event = CompletionEvent(
        correlation_key="1", service=Service.TFACTORY, task_id="t", status=status, outcome=outcome
    )
    assert event.status == expected


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        ("triaged", "failure"),
        ("triaged_empty", "empty"),
        ("triaged", "human_review"),
        ("triaged", ""),
    ],
)
def test_a_failed_verify_blocks_the_card_and_says_why(client, cards, status, outcome):
    key = _testing(client, cards)

    _send(client, status, outcome=outcome, halt_reason=REASON)

    assert _state(cards, key) == ("failed", "blocked")
    assert REASON in _entry(cards, key, "test")["detail"]


def test_a_message_without_a_verdict_waits_for_the_poll(client, cards):
    key = _testing(client, cards)

    _send(client)

    assert _state(cards, key) == ("dispatched", "in_progress")


def test_a_polled_failure_blocks_the_card(client, cards, poll):
    key = _testing(client, cards)

    poll(_row("failure"))

    assert _state(cards, key) == ("failed", "blocked")


@pytest.mark.parametrize("outcome", [None, "success"])
def test_a_poll_does_not_undo_a_failed_verify(client, cards, items, outcome):
    """TFactory's list leaves out the gates the event applies (ceiling, review)."""
    _testing(client, cards)
    _send(client, outcome="failure", halt_reason=REASON, phase="triager_complete")
    row = _row(outcome).list_items()[0]

    items.upsert_snapshot(
        "task-7",
        Service.TFACTORY,
        ServiceState(task_id="task-7", status=row.status, phase="triager_complete"),
    )

    slice_ = items.get("task-7").tfactory
    assert slice_.status == "verify_failed"
    assert slice_.extra["halt_reason"] == REASON


def test_a_poll_does_not_undo_a_failed_generated_empty(client, cards, items):
    """The list sends no outcome for ``generated_empty``."""
    _testing(client, cards)
    _send(client, "generated_empty", outcome="failure", halt_reason=REASON)

    items.upsert_snapshot(
        "task-7", Service.TFACTORY, ServiceState(task_id="task-7", status="generated_empty")
    )

    slice_ = items.get("task-7").tfactory
    assert slice_.status == "verify_failed"
    assert slice_.extra["halt_reason"] == REASON


def test_a_rerun_replaces_a_failed_verify(client, cards, items):
    _testing(client, cards)
    _send(client, outcome="failure")
    for status in ("generating", "triaged"):
        items.upsert_snapshot(
            "task-7", Service.TFACTORY, ServiceState(task_id="task-7", status=status)
        )

    assert items.get("task-7").tfactory.status == "triaged"


def test_a_late_failure_event_fails_a_polled_done_test(client, cards, poll):
    """A poll can settle the stage before the event that names the gate arrives."""
    key = _testing(client, cards)
    poll(_row("success"))
    assert _state(cards, key) == ("done", "done")

    _send(client, outcome="human_review", halt_reason=REASON)

    assert _state(cards, key) == ("failed", "blocked")
    assert REASON in _entry(cards, key, "test")["detail"]


@pytest.mark.parametrize("other", [{"task_id": "task-8"}, {"project_id": "other-project"}])
def test_a_late_failure_of_another_task_leaves_a_done_test(client, cards, poll, other):
    key = _testing(client, cards)
    poll(_row("success"))

    _send(client, outcome="failure", **other)

    assert _state(cards, key) == ("done", "done")
    # Nor does a later event of another stage, which reads the same slice.
    _send(client, "completed", "ev-late", service="aifactory", task_id="code-1")
    assert _state(cards, key) == ("done", "done")


def test_a_listed_failure_without_a_phase_keeps_the_reason(client, cards, items):
    _testing(client, cards)
    _send(client, outcome="failure", halt_reason=REASON, phase="triager_complete")

    items.upsert_snapshot(
        "task-7", Service.TFACTORY, ServiceState(task_id="task-7", status="verify_failed")
    )

    slice_ = items.get("task-7").tfactory
    assert slice_.phase == "triager_complete"
    assert slice_.extra["halt_reason"] == REASON


@pytest.mark.parametrize("service", [Service.PFACTORY, Service.AIFACTORY])
def test_only_tfactory_outcome_rewrites_a_status(service):
    event = CompletionEvent(
        correlation_key="1", service=service, task_id="t", status="completed", outcome="failure"
    )
    assert event.status == "completed"


def test_another_tasks_poll_replaces_a_failed_verify(client, cards, items):
    _testing(client, cards)
    _send(client, outcome="failure")

    items.upsert_snapshot(
        "task-7", Service.TFACTORY, ServiceState(task_id="task-8", status="triaged")
    )

    assert items.get("task-7").tfactory.status == "triaged"


def test_a_held_verify_keeps_its_phase(client, cards, items):
    _testing(client, cards)
    _send(client, outcome="failure", halt_reason=REASON, phase="triager_complete")

    items.upsert_snapshot(
        "task-7",
        Service.TFACTORY,
        ServiceState(task_id="task-7", status="triaged", phase="other"),
    )

    slice_ = items.get("task-7").tfactory
    assert (slice_.status, slice_.phase) == ("verify_failed", "triager_complete")
    assert slice_.extra["halt_reason"] == REASON


def test_the_halt_reason_is_bounded():
    event = CompletionEvent(
        correlation_key="1",
        service=Service.TFACTORY,
        task_id="t",
        status="triaged",
        halt_reason="x" * 600,
    )
    assert len(event.halt_reason) == 500


@pytest.mark.parametrize("project", [{"project_id": "other-project"}, {}])
def test_another_projects_polled_failure_leaves_a_done_test(client, cards, items, poll, project):
    key = _testing(client, cards)
    poll(_row("success"))
    # No project at all is what the adapter sends when two projects hold the id.
    items.upsert_snapshot(
        "task-7",
        Service.TFACTORY,
        ServiceState(task_id="task-7", status="verify_failed", extra=project),
    )

    _send(client, "completed", "ev-late", service="aifactory", task_id="code-1")

    assert _state(cards, key) == ("done", "done")


def test_another_projects_failed_verify_is_not_held(client, cards, items):
    _testing(client, cards)
    _send(client, outcome="failure", project_id="other-project")

    items.upsert_snapshot(
        "task-7",
        Service.TFACTORY,
        ServiceState(task_id="task-7", status="triaged", extra={"project_id": TF_PROJECT}),
    )

    assert items.get("task-7").tfactory.status == "triaged"


FAILED_AT, AGAIN_AT = "2030-01-01T10:00:00+00:00", "2030-01-01T11:00:00+00:00"


def _failed(client, cards):
    key = _testing(client, cards)
    _send(
        client,
        outcome="failure",
        halt_reason=REASON,
        project_id=TF_PROJECT,
        updated_at=FAILED_AT,
    )
    assert _state(cards, key) == ("failed", "blocked")
    return key


def _again(client, event_id="ev-again", **extra):
    body = {"outcome": "success", "project_id": TF_PROJECT, "updated_at": AGAIN_AT, **extra}
    _send(client, event_id=event_id, **body)


def test_a_later_success_of_the_same_task_finishes_a_failed_test(client, cards):
    """#767: the stage and the card say the same."""
    key = _failed(client, cards)

    _again(client)

    assert _state(cards, key) == ("done", "done")
    assert REASON not in _entry(cards, key, "test")["detail"]
    # And a failure after that counts again.
    later = "2030-01-01T12:00:00+00:00"
    _send(client, event_id="ev-3", outcome="failure", project_id=TF_PROJECT, updated_at=later)
    assert _state(cards, key) == ("failed", "blocked")


@pytest.mark.parametrize(
    "other",
    [
        {"task_id": "task-8"},
        {"project_id": "other-project"},
        {"project_id": None},
        {"outcome": "human_review"},
        {"outcome": None},
        {"updated_at": "2030-01-01T09:00:00+00:00"},
        {"updated_at": "2030-01-01T10:30:00+01:00"},  # 09:30 UTC
        {"updated_at": None},  # the time of arrival is not the time of the test
        {"phase": "worker", "status": "completed"},
    ],
)
def test_no_other_result_finishes_a_failed_test(client, cards, other):
    key = _failed(client, cards)

    _again(client, **other)

    assert _state(cards, key)[0] == "failed"


def test_a_success_has_to_beat_the_newest_failure(client, cards):
    key = _failed(client, cards)
    noon = "2030-01-01T12:00:00+00:00"
    _send(client, event_id="ev-2", outcome="failure", project_id=TF_PROJECT, updated_at=noon)

    assert _entry(cards, key, "test")["verdict_at"] == noon
    _again(client)  # 11:00
    assert _state(cards, key) == ("failed", "blocked")


def test_a_success_has_to_beat_the_time_of_a_polled_failure(client, cards, poll):
    key = _testing(client, cards)
    poll(_row("failure", at=FAILED_AT))
    assert _state(cards, key) == ("failed", "blocked")
    assert _entry(cards, key, "test")["verdict_at"] == FAILED_AT

    _again(client, updated_at="2030-01-01T09:59:00+00:00")
    assert _state(cards, key) == ("failed", "blocked")
    _again(client, event_id="ev-new", updated_at="2030-01-01T10:01:00+00:00")
    assert _state(cards, key) == ("done", "done")


def test_a_run_that_broke_off_counts_with_its_own_time(client, cards):
    key = _testing(client, cards)
    noon = "2030-01-01T12:00:00+00:00"
    for number, at in enumerate((FAILED_AT, noon)):
        _send(
            client,
            status="triager_failed",
            event_id=f"ev-{number}",
            outcome="failure",
            project_id=TF_PROJECT,
            updated_at=at,
        )
        assert _entry(cards, key, "test")["verdict_at"] == at
    _again(client)  # 11:00
    assert _state(cards, key) == ("failed", "blocked")


def test_another_tasks_end_does_not_finish_a_failed_test(client, cards):
    key = _failed(client, cards)
    _again(client, event_id="ev-other", task_id="task-8")
    _again(client, updated_at="2030-01-01T09:59:00+00:00")
    assert _state(cards, key)[0] == "failed"
    assert cards.get(key).status != "done"


def test_an_older_failure_does_not_undo_a_newer_success(client, cards):
    key = _failed(client, cards)
    _again(client, updated_at="2030-01-01T12:00:00+00:00")
    assert _state(cards, key) == ("done", "done")

    late = {"outcome": "failure", "project_id": TF_PROJECT, "updated_at": AGAIN_AT}
    _send(client, event_id="ev-late", correlation_key="tf-own-key", **late)
    assert _state(cards, key) == ("done", "done")


def test_a_test_that_failed_before_the_time_was_kept_can_still_recover(client, cards):
    key = _failed(client, cards)

    def forget(runs):
        runs["test"].pop("verdict_at")
        return runs, {}

    cards.update_stage_runs(key, forget)
    _again(client)
    assert _state(cards, key)[0] == "failed"
    noon = "2030-01-01T12:00:00+00:00"
    _send(client, event_id="ev-2", outcome="failure", project_id=TF_PROJECT, updated_at=noon)
    _again(client, event_id="ev-3", updated_at="2030-01-01T13:00:00+00:00")
    assert _state(cards, key) == ("done", "done")


# ── #779: a run with rejected tests is not simply done ────────────────────────


def _evidence(accepted, flagged, rejected):
    """TFactory's completion event: ``outcome`` is success while anything passed."""
    return {
        "outcome": "success",
        "evidence": {
            "proof_kind": "tests",
            "verdicts": accepted + flagged + rejected,
            "accepted": accepted,
            "flagged": flagged,
            "rejected": rejected,
        },
    }


@pytest.mark.parametrize(
    ("counts", "said"),
    [
        ((22, 1, 1), "tests rejected: 1 of 24 (22 accepted, 1 flagged)"),
        ((14, 0, 2), "tests rejected: 2 of 16 (14 accepted, 0 flagged)"),
    ],
)
def test_rejected_tests_block_the_card_with_the_counts(client, cards, counts, said):
    key = _testing(client, cards)

    _send(client, **_evidence(*counts))

    assert _state(cards, key) == ("failed", "blocked")
    assert _entry(cards, key, "test")["detail"] == f"verify_failed_tests_rejected: {said}"


@pytest.mark.parametrize(
    "extra",
    [
        _evidence(17, 2, 0),  # flagged is not rejected
        {"outcome": "success"},  # an older TFactory sends no counts
        {"outcome": "success", "evidence": {"rejected": "2"}},
        {"outcome": "success", "evidence": {"rejected": True}},
    ],
)
def test_a_run_without_rejects_is_done_as_before(client, cards, extra):
    key = _testing(client, cards)

    _send(client, **extra)

    assert _state(cards, key) == ("done", "done")


def test_moving_the_card_to_done_accepts_the_rejects(client, cards):
    key = _testing(client, cards)
    _send(client, time="2030-01-01T00:00:00+00:00", **_evidence(14, 0, 2))

    assert client.patch(f"/api/cards/{key}", json={"status": "done"}).status_code == 200

    entry = _entry(cards, key, "test")
    assert (entry["status"], entry["accepted"]) == ("done", True)
    assert "tests rejected: 2 of 16" in entry["detail"]
    assert "accepted by" in entry["detail"]
    # The same verdict again, and a later report of another stage, change nothing.
    _send(client, event_id="ev-again", time="2030-01-01T00:00:00+00:00", **_evidence(14, 0, 2))
    _send(client, "completed", "ev-late", service="aifactory", task_id="code-1")
    assert _state(cards, key) == ("done", "done")

    # A newer run with rejects is a new verdict.
    _send(client, event_id="ev-new", time="2031-01-01T00:00:00+00:00", **_evidence(20, 0, 1))
    assert _state(cards, key) == ("failed", "blocked")
    assert _entry(cards, key, "test")["accepted"] is None


def test_moving_another_failed_test_to_done_records_no_acceptance(client, cards):
    key = _testing(client, cards)
    _send(client, outcome="failure", halt_reason=REASON)

    client.patch(f"/api/cards/{key}", json={"status": "done"})

    assert _entry(cards, key, "test")["status"] == "failed"


def test_rejected_tests_can_be_sent_back_to_the_build(client, cards, items):
    _testing(client, cards)
    _send(client, "completed", "ev-code2", service="aifactory", task_id="p:001")
    _send(client, **_evidence(14, 0, 2))

    action = propose_reject_review(items, "task-7")

    assert action is not None
    assert action.endpoint == "/api/tasks/p:001/apply-correction"
    assert "tests rejected: 2 of 16" in action.payload["fix_request_md"]


def test_only_a_test_verdict_settles_a_listed_test(client, cards, items):
    """#779 F2: the list says done while the poll still waits to check the rejects."""
    key = _testing(client, cards)
    state = ServiceState(task_id="task-7", status="triaged", extra={"project_id": TF_PROJECT})
    items.upsert_snapshot("task-7", Service.TFACTORY, state)

    _send(client, "completed", "ev-other", service="aifactory", task_id="code-1")

    assert _state(cards, key) == ("dispatched", "in_progress")


def test_a_late_copy_of_the_accepted_run_does_not_block_again(client, cards):
    """#779 F6: the same verdict arriving after the answer, stamped later."""
    key = _testing(client, cards)
    _send(client, time="2030-01-01T00:00:00+00:00", **_evidence(14, 0, 2))
    client.patch(f"/api/cards/{key}", json={"status": "done"})

    _send(client, event_id="ev-delayed", time="2030-01-01T00:05:00+00:00", **_evidence(14, 0, 2))

    assert _state(cards, key) == ("done", "done")


def test_a_verdict_that_changed_is_not_accepted(client, cards, monkeypatch):
    """#779 F5: the person answered another verdict than the one now on the card."""
    key = _testing(client, cards)
    _send(client, time="2030-01-01T00:00:00+00:00", **_evidence(14, 0, 2))
    update = cards.update

    def newer_first(card_key, changes, **kwargs):
        monkeypatch.setattr(cards, "update", update)
        _send(client, event_id="ev-new", time="2031-01-01T00:00:00+00:00", **_evidence(9, 0, 7))
        return update(card_key, changes, **kwargs)

    monkeypatch.setattr(cards, "update", newer_first)
    resp = client.patch(f"/api/cards/{key}", json={"status": "done"})

    assert resp.status_code == 409, resp.text
    assert _state(cards, key) == ("failed", "blocked")


@pytest.mark.parametrize("wrapped", [False, True])
def test_the_relay_forwards_the_counts(wrapped):
    """#779 F1: a relayed success with rejects must not settle as done."""
    ids = {"correlation_key": "task-7", "task_id": "task-7", "status": "done"}
    body = {**ids, **_evidence(1, 0, 2)}
    raw = {"type": "completion", "payload": body} if wrapped else body

    event = parse_upstream_message(Service.TFACTORY, json.dumps(raw))

    assert event is not None and event.status == TESTS_REJECTED


def test_done_pressed_while_a_retry_starts_is_refused(client, cards, monkeypatch):
    """#779 r2 F3: the rejection the person answered is no longer on the card."""
    key = _testing(client, cards)
    _send(client, **_evidence(14, 0, 2))
    update = cards.update

    def retry_first(card_key, changes, **kwargs):
        monkeypatch.setattr(cards, "update", update)
        act(client, key, "test")
        return update(card_key, changes, **kwargs)

    monkeypatch.setattr(cards, "update", retry_first)
    resp = client.patch(f"/api/cards/{key}", json={"status": "done"})

    assert resp.status_code == 409, resp.text
    assert _entry(cards, key, "test")["status"] == "dispatched"

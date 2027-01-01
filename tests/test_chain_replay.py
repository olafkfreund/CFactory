"""#763: a hard card walks plan, build and test on the real services' messages.

Replays the proof run of 2026-12-28 (FCT-185): each service names the run by its own
key, AIFactory opens the pull request and starts TFactory itself. No model, no network.
"""

# ruff: noqa: F811 — pytest fixtures imported from the card tests

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from cards_harness import CONTRACT, Upstream
from cfactory import card_intake
from cfactory.adapters.aifactory import AIFactoryAdapter
from cfactory.adapters.base import AdapterError
from cfactory.adapters.pfactory import PFactoryAdapter
from cfactory.adapters.tfactory import TFactoryAdapter
from cfactory.card_intake import (
    AIFACTORY_INTAKE_ENDPOINT,
    PFACTORY_INTAKE_ENDPOINT,
    TFACTORY_INTAKE_ENDPOINT,
)
from cfactory.models import Service, WorkItem
from cfactory.upstream_ws import parse_upstream_message
from test_card_poll_settle import poll  # noqa: F401 — fixture
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    items,
    stop,
)

SESSION = "448-roombook"
SPEC = "001-roombook"
BUILD = f"proj-1:{SPEC}"  # the intake project of the card fixtures
BUILD_KEY = f"af-{BUILD}"
TF_PROJECT = "fd879c94-0396-4222-a985-0812f17af67d"
ISSUE_KEY = "owner/roombook#1"


@pytest.fixture
def upstream():
    """What the two doors answered. TFactory's is there only to be counted."""
    up = Upstream()
    up.overrides = {
        PFACTORY_INTAKE_ENDPOINT: (200, {"session_id": SESSION, "status": "ingested"}),
        AIFACTORY_INTAKE_ENDPOINT: (
            200,
            {
                "success": True,
                "task_id": BUILD,
                "spec_id": SPEC,
                "correlation_key": BUILD_KEY,
                "tfactory_handoff": True,
            },
        ),
    }
    return up


def _now(minutes: int = 0) -> str:
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()


def _event(client, service, key, task_id, status, **extra):
    body = {
        "correlation_key": key,
        "service": service,
        "task_id": task_id,
        "status": status,
        "updated_at": _now(),
        **extra,
    }
    resp = client.post("/api/events", json=body)
    assert resp.status_code == 200, resp.text


def _planned(client) -> str:
    """Up to a dispatched build: the plan is emitted under the key of its issue."""
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    _event(client, "pfactory", ISSUE_KEY, SESSION, "emitted", phase="emit")
    return key


def _built(client):
    _event(client, "aifactory", BUILD_KEY, BUILD, "running", phase="act")
    _event(client, "aifactory", BUILD_KEY, BUILD, "completed", phase="act")


def _tested(client, outcome="success", project=TF_PROJECT, key=BUILD_KEY, **extra):
    _event(
        client,
        "tfactory",
        key,
        SPEC,
        "triaged",
        phase="triager_complete",
        project_id=project,
        outcome=outcome,
        **extra,
    )


def _listing(cls, *rows):
    adapter = cls("http://upstream.invalid")
    now = _now()
    adapter._get_json = lambda _path: [{"updated_at": now, **row} for row in rows]
    return adapter


def _pull_request_open():
    return _listing(
        AIFactoryAdapter,
        {"id": BUILD, "status": "human_review", "reviewReason": "awaiting_merge"},
    )


def _counts(_path: str) -> dict:
    """TFactory's task route: ``status_json`` is the run's ``status.json``."""
    return {"status_json": {"status": "triaged", "verdicts_count": 3, "accepted_count": 3}}


def _unreachable(_path: str) -> None:
    raise AdapterError("tfactory unreachable")


def _verified(project=TF_PROJECT, key=BUILD_KEY, status="triaged", spec_id=SPEC, detail=_counts):
    row = {
        "spec_id": spec_id,
        "project_id": project,
        "status": status,
        "outcome": "success",
        "correlation_key": key,
    }
    adapter = _listing(TFactoryAdapter, row)
    adapter._get_detail = detail
    return adapter


def _states(cards, key):
    runs = cards.get(key).stage_runs
    return [runs[s]["status"] for s in ("plan", "code", "test")], cards.get(key).status


def test_the_whole_chain_finishes_the_card(client, cards, upstream):
    key = _planned(client)
    assert _states(cards, key) == (["done", "dispatched", "queued"], "in_progress")

    _built(client)
    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")

    _tested(client)
    assert _states(cards, key) == (["done", "done", "done"], "done")
    assert _entry(cards, key, "test")["upstream_project"] == TF_PROJECT
    # One paid build, one paid verification, and the latter is AIFactory's.
    assert upstream.paths == [PFACTORY_INTAKE_ENDPOINT, AIFACTORY_INTAKE_ENDPOINT]


def test_the_owner_only_approves(client, cards, poll, upstream):
    """Run, then one approval in PFactory: the approved plan is built (#762, #764)."""
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    assert upstream.payload_for(PFACTORY_INTAKE_ENDPOINT)["process"] is True

    session = {"session_id": SESSION, "correlation_key": ISSUE_KEY}
    poll(
        _listing(PFactoryAdapter, {**session, "status": "processed", "board_state": "human_review"})
    )
    assert _states(cards, key) == (["dispatched", "queued", "queued"], "in_progress")
    assert _entry(cards, key, "plan")["detail"] == "waits for you: read and approve the plan"

    poll(_listing(PFactoryAdapter, {**session, "status": "approved", "board_state": "done"}))
    assert upstream.contract_reads == [f"/api/plan/sessions/{SESSION}/emit-contract"]
    assert upstream.payload_for(AIFACTORY_INTAKE_ENDPOINT)["contract"] == CONTRACT

    _built(client)
    _tested(client)
    assert _states(cards, key) == (["done", "done", "done"], "done")


def test_a_failed_verdict_blocks_the_card_and_says_why(client, cards):
    key = _planned(client)
    _built(client)

    _tested(client, "human_review", halt_reason="dependency_review: 'fastapi' is not pinned")

    assert _states(cards, key) == (["done", "done", "failed"], "blocked")
    assert "not pinned" in _entry(cards, key, "test")["detail"]


def test_polling_alone_finishes_the_card(client, cards, poll, upstream, monkeypatch):
    """Every event after the plan's is lost, and the test ended before the build settled."""
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _planned(client)
    ended_before_the_card_knew = _verified()

    poll(_pull_request_open())
    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")

    poll(ended_before_the_card_knew)
    assert _states(cards, key) == (["done", "done", "done"], "done")
    assert TFACTORY_INTAKE_ENDPOINT not in upstream.paths


@pytest.mark.parametrize(
    "answer",
    [
        _counts,
        lambda _path: {"status_json": {"status": "triaged"}},  # an older TFactory: no counts
        lambda _path: None,  # the task route answers 404
    ],
)
def test_a_poll_waits_for_the_counts_and_then_finishes(client, cards, poll, monkeypatch, answer):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _planned(client)
    poll(_pull_request_open())

    poll(_verified(detail=_unreachable))
    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")

    poll(_verified(detail=answer))  # the next pass asks again
    assert _states(cards, key) == (["done", "done", "done"], "done")


def test_events_told_twice_change_nothing(client, cards, upstream):
    key = _planned(client)
    for _ in range(2):
        _built(client)
    for _ in range(2):
        _tested(client)

    assert _states(cards, key) == (["done", "done", "done"], "done")
    assert len(upstream.calls) == 2


def test_the_same_spec_id_of_another_build_is_not_this_test(client, cards, poll, monkeypatch):
    """Spec ids repeat across projects; only the build's key ties the run to the card."""
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _planned(client)
    _built(client)

    _tested(client, "human_review", project="other", key=f"af-other:{SPEC}")
    poll(_verified(project="other", key=f"af-other:{SPEC}"))

    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")


def test_an_aifactory_that_does_not_hand_over_leaves_the_test_to_the_card(client, cards, upstream):
    code, body = upstream.overrides[AIFACTORY_INTAKE_ENDPOINT]
    upstream.overrides[AIFACTORY_INTAKE_ENDPOINT] = (code, {**body, "tfactory_handoff": False})
    key = _planned(client)

    _built(client)

    assert upstream.paths[-1] == TFACTORY_INTAKE_ENDPOINT
    assert _states(cards, key)[0] == ["done", "done", "dispatched"]


def test_a_card_joined_on_the_builds_own_key_follows_the_same_run(client, cards, upstream):
    """A card whose build was its first send has the build's key: the older path."""
    key = _planned(client)
    cards.update_stage_runs(key, lambda runs: (runs, {"correlation_key": BUILD_KEY}))

    _built(client)
    _tested(client)

    assert _entry(cards, key, "test")["upstream_project"] == TF_PROJECT
    assert (_entry(cards, key, "test")["status"], cards.get(key).status) == ("done", "done")
    assert TFACTORY_INTAKE_ENDPOINT not in upstream.paths


def test_a_hand_over_that_never_came_is_said_and_not_sent(
    client, cards, poll, upstream, monkeypatch
):
    key = _planned(client)
    _built(client)
    other = _verified(project="other", key=f"af-other:{SPEC}")

    poll(other)
    assert _entry(cards, key, "test")["detail"] == "started by AIFactory"

    monkeypatch.setattr(card_intake, "_ADOPT_WAIT", timedelta(0))
    poll(other)
    assert "reported no test run" in _entry(cards, key, "test")["detail"]
    assert _states(cards, key)[0][2] == "dispatched"
    assert TFACTORY_INTAKE_ENDPOINT not in upstream.paths


def test_a_stop_before_the_run_is_known_reaches_no_other_run(client, cards, upstream):
    """The spec id alone could be another project's run."""
    key = _planned(client)
    _built(client)
    sent = len(upstream.calls)

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert answer["reason"] == "no_upstream_id"
    assert len(upstream.calls) == sent


@pytest.mark.parametrize("action", ["test", "run"])
def test_a_press_after_the_build_follows_the_started_test(client, cards, upstream, action):
    """A build sent on its own has no queued test; a press must not pay for a second."""
    key = _planned(client)

    def forget(runs):
        runs.pop("test")
        return runs, {}

    cards.update_stage_runs(key, forget)
    _built(client)
    act(client, key, action)

    assert _entry(cards, key, "test")["adopted"] is True
    assert TFACTORY_INTAKE_ENDPOINT not in upstream.paths

    stop(client, key, _entry(cards, key, "test"), "test", mark_ended=True)
    aged = {**_entry(cards, key, "test"), "status": "stopped", "stop_relay_at": None}
    cards.update_stage_runs(key, lambda runs: ({**runs, "test": aged}, {}))
    act(client, key, "test")
    assert upstream.paths[-1] == TFACTORY_INTAKE_ENDPOINT  # the person's own run


def test_two_cards_on_one_build_get_no_stop_target(client, cards, poll, monkeypatch):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    first, second = _planned(client), _card(client, tier="hard")["card_key"]
    _built(client)
    copied = cards.get(first).stage_runs
    cards.update_stage_runs(second, lambda _runs: (copied, {"status": "in_progress"}))

    poll(_verified())
    _tested(client)

    for key in (first, second):
        assert _entry(cards, key, "test")["upstream_id"] is None
        assert _entry(cards, key, "test")["status"] == "dispatched"


def test_a_foreign_verdict_on_the_cards_own_key_is_not_taken(client, cards):
    key = _planned(client)
    _built(client)

    _tested(client, "human_review", project="other", key=cards.get(key).correlation_key)

    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")


def test_only_the_adopted_spec_names_the_project(client, cards, poll):
    key = _planned(client)
    _built(client)

    poll(_verified(spec_id=BUILD))

    assert _entry(cards, key, "test")["upstream_project"] is None


def test_a_failed_verdict_stands_when_the_build_reports_again(client, cards):
    key = _planned(client)
    _built(client)
    _tested(client, "human_review")

    _event(client, "aifactory", cards.get(key).correlation_key, BUILD, "completed", phase="act")

    assert _states(cards, key) == (["done", "done", "failed"], "blocked")


def test_a_run_that_comes_late_takes_the_warning_back(client, cards, poll, monkeypatch):
    monkeypatch.setattr(card_intake, "_ADOPT_WAIT", timedelta(0))
    key = _planned(client)
    _built(client)
    poll(_verified(project="other", key=f"af-other:{SPEC}"))
    assert "reported no test run" in _entry(cards, key, "test")["detail"]

    poll(_verified(status="generating"))

    assert _entry(cards, key, "test")["detail"] == "started by AIFactory"


def test_a_late_failure_outlives_an_older_success_on_the_cards_key(client, cards):
    key = _planned(client)
    _built(client)
    _tested(client)
    own = cards.get(key).correlation_key
    _tested(client, key=own)
    _tested(client, "human_review")
    assert _states(cards, key) == (["done", "done", "failed"], "blocked")

    _event(client, "aifactory", own, BUILD, "completed", phase="act")

    assert _states(cards, key) == (["done", "done", "failed"], "blocked")


def test_a_run_named_like_the_build_is_not_the_test(client, cards, poll, monkeypatch):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _planned(client)
    _built(client)
    verdict = {"phase": "triager_complete", "project_id": TF_PROJECT, "outcome": "human_review"}

    _event(client, "tfactory", BUILD_KEY, BUILD_KEY, "triaged", **verdict)
    assert _entry(cards, key, "test")["upstream_project"] is None

    poll(_verified(status="generating"))
    poll(_verified(spec_id=BUILD_KEY))
    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")


def test_a_report_from_before_this_build_names_and_settles_nothing(client, cards, poll):
    old_row = _verified(project="old")
    before = _now()
    key = _planned(client)
    _built(client)

    poll(old_row)
    _tested(client, "human_review", project="old", updated_at=before)
    assert _entry(cards, key, "test")["upstream_project"] is None

    poll(_verified(status="generating"))
    _tested(client, "human_review", updated_at=before)
    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")


def test_a_test_stopped_meanwhile_is_not_started_again(client, cards):
    key = _planned(client)
    _built(client)
    queued = {"status": "queued", "run_id": "r1", "revision": 1}

    def rewind(status):
        return lambda runs: ({**runs, "test": {**queued, "status": status}}, {})

    waiting = cards.update_stage_runs(key, rewind("queued"))
    cards.update_stage_runs(key, rewind("stopped"))

    assert card_intake._adopt_test(cards, waiting)["dispatched"] is False
    assert _entry(cards, key, "test")["status"] == "stopped"


def test_a_live_message_settles_only_with_its_verdict(client, cards):
    key = _planned(client)
    _built(client)

    def relayed(**extra):
        body = {
            "correlation_key": BUILD_KEY,
            "task_id": SPEC,
            "project_id": TF_PROJECT,
            "status": "triaged",
            "time": _now(),
            **extra,
        }
        event = parse_upstream_message(Service.TFACTORY, json.dumps(body))
        item = WorkItem(correlation_key=BUILD_KEY)
        card_intake.apply_status(cards, item, event=event)

    relayed()
    assert _entry(cards, key, "test")["status"] == "dispatched"

    relayed(outcome="human_review", halt_reason="dependency_review: not pinned")
    assert _states(cards, key) == (["done", "done", "failed"], "blocked")
    assert "not pinned" in _entry(cards, key, "test")["detail"]


def test_an_old_verdict_on_a_shared_key_does_not_finish_the_test(client, cards, poll):
    before = _now()
    key = _planned(client)
    cards.update_stage_runs(key, lambda runs: (runs, {"correlation_key": BUILD_KEY}))
    _built(client)
    poll(_verified(status="generating"))
    assert _entry(cards, key, "test")["upstream_project"] == TF_PROJECT

    _tested(client, updated_at=before)

    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")


def test_a_late_failure_stands_for_a_test_the_card_sent(client, cards, upstream):
    code, body = upstream.overrides[AIFACTORY_INTAKE_ENDPOINT]
    upstream.overrides[AIFACTORY_INTAKE_ENDPOINT] = (code, {**body, "tfactory_handoff": False})
    answer = {"task_id": SPEC, "workspace_project_id": TF_PROJECT, "correlation_key": "tf-own"}
    upstream.overrides[TFACTORY_INTAKE_ENDPOINT] = (200, answer)
    key = _planned(client)
    _built(client)
    own = cards.get(key).correlation_key
    _tested(client, key=own)
    _tested(client, "human_review", key="tf-own")

    _event(client, "aifactory", own, BUILD, "completed", phase="act")

    assert _states(cards, key) == (["done", "done", "failed"], "blocked")

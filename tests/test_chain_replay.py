"""#763: a hard card walks plan, build and test on the real services' messages.

Replays the proof run of 2026-12-28 (FCT-185): each service names the run by its own
key, AIFactory opens the pull request and starts TFactory itself. No model, no network.
"""

# ruff: noqa: F811 — pytest fixtures imported from the card tests

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cards_harness import Upstream
from cfactory import card_intake
from cfactory.adapters.aifactory import AIFactoryAdapter
from cfactory.adapters.tfactory import TFactoryAdapter
from cfactory.card_intake import (
    AIFACTORY_INTAKE_ENDPOINT,
    PFACTORY_INTAKE_ENDPOINT,
    TFACTORY_INTAKE_ENDPOINT,
)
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


def _listing(cls, **row):
    adapter = cls("http://upstream.invalid")
    adapter._get_json = lambda _path: [{"updated_at": _now(1), **row}]
    return adapter


def _pull_request_open():
    return _listing(
        AIFactoryAdapter, id=BUILD, status="human_review", reviewReason="awaiting_merge"
    )


def _verified(project=TF_PROJECT, key=BUILD_KEY):
    return _listing(
        TFactoryAdapter,
        spec_id=SPEC,
        project_id=project,
        status="triaged",
        outcome="success",
        correlation_key=key,
    )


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

    poll(_pull_request_open())
    assert _states(cards, key) == (["done", "done", "dispatched"], "in_progress")

    poll(_verified())
    assert _states(cards, key) == (["done", "done", "done"], "done")
    assert TFACTORY_INTAKE_ENDPOINT not in upstream.paths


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

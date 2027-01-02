"""A card's test stage verifies the branch its own build is on (#717)."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cfactory import card_intake, card_ops
from cfactory.adapters.tfactory import TFactoryAdapter
from test_card_stage_actions import (  # noqa: F401 - fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    act_mcp,
    audit,
    cards,
    client,
    complete,
    items,
    upstream,
)
from test_card_stage_rerun import RECOVER_PATH, RECOVERED, _marked, _relay_done, mark, stop

CODE = card_intake.AIFACTORY_INTAKE_ENDPOINT
INGEST = card_intake.TFACTORY_INTAKE_ENDPOINT
TASK = {"task_id": "spec", "workspace_project_id": "FCT"}  # TFactory's ingest answer
BRANCH = "aifactory/003-ship"
# What AIFactory's from-issue answers; the key is the one `complete` reports on.
FROM_ISSUE = {"task_id": "proj-1:003-ship", "spec_id": "003-ship", "correlation_key": "task-7"}


def _built(client, upstream, action: str = "code") -> str:
    """A card whose code stage has completed."""
    upstream.overrides.setdefault(CODE, (200, FROM_ISSUE))
    key = _card(client)["card_key"]
    act(client, key, action)
    if action == "run":
        complete(client, "pfactory", "ev-plan")
    # AIFactory's event carries the id its intake answered.
    built = upstream.overrides[CODE][1].get("task_id", "task-7")
    complete(client, "aifactory", "ev-code", task_id=built)
    return key


def _sent_branch(upstream) -> object:
    payload = upstream.payload_for(INGEST)
    assert payload is not None
    assert "source_branch" not in payload  # TFactory would push its tests to it
    return payload.get("ref")


def test_the_sequence_tests_the_built_branch(client, cards, upstream):
    """The queued test attempt, sent when the code event lands."""
    key = _built(client, upstream, "run")
    assert _sent_branch(upstream) == BRANCH
    assert _entry(cards, key, "test")["build_ref"] == BRANCH


@pytest.mark.parametrize("press", [act, act_mcp], ids=["rest", "mcp"])
def test_a_manual_test_sends_the_branch(client, upstream, press):
    key = _built(client, upstream)
    press(client, key, "test")
    assert _sent_branch(upstream) == BRANCH


def test_a_card_with_no_code_run_is_sent_as_before(client, cards, upstream):
    """Code recorded done with nothing sent: no build of this card to name."""
    key = _card(client)["card_key"]
    cards.update(key, {"correlation_key": "task-7", "stage_runs": {"code": {"status": "done"}}})

    assert act(client, key, "test").json()["stage"]["dispatched"] is True

    assert not {"ref", "source_branch"} & set(upstream.payload_for(INGEST))


def test_an_unknown_branch_sends_nothing_and_says_so(client, cards, upstream):
    upstream.overrides[CODE] = (200, {"correlation_key": "task-7"})  # no task id
    key = _built(client, upstream)

    assert act(client, key, "test").json()["stage"]["dispatched"] is False

    assert INGEST not in upstream.paths
    entry = _entry(cards, key, "test")
    assert entry["status"] == "failed" and "branch of this card's build" in entry["detail"]
    assert cards.get(key).status == "blocked"


def test_a_build_in_another_repository_is_not_tested_here(client, cards, upstream):
    key = _built(client, upstream)
    runs = cards.get(key).stage_runs
    cards.update(key, {"stage_runs": {**runs, "code": {**runs["code"], "repository_id": 99}}})

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    assert INGEST not in upstream.paths


def test_a_build_in_another_project_is_not_tested_here(client, upstream):
    """Spec ids repeat across projects: the same branch name is another build."""
    upstream.overrides[CODE] = (200, {**FROM_ISSUE, "task_id": "other:003-ship"})
    key = _built(client, upstream)

    assert act(client, key, "test").json()["stage"]["dispatched"] is False
    assert INGEST not in upstream.paths


def test_a_re_run_never_repeats_a_test_of_the_default_branch(client, cards, upstream):
    upstream.overrides[CODE] = (200, FROM_ISSUE)
    key = _marked(client, cards, upstream)
    runs = cards.get(key).stage_runs  # as recorded before this fix: no branch
    old = {k: v for k, v in runs["test"].items() if k != "build_ref"}
    cards.update(key, {"stage_runs": {**runs, "test": old}})

    for _ in range(2):  # the refused attempt must not open the way for the next one
        assert act(client, key, "test").json()["stage"]["dispatched"] is False
        assert "did not verify this build's branch" in _entry(cards, key, "test")["detail"]
        _relay_done(cards, key, "test")

    assert not any(path.endswith("/recover") for path in upstream.paths)


@pytest.mark.parametrize("seen_by", ["event", "poll"])
def test_the_branch_leaves_the_attempts_own_id(  # noqa: PLR0913 — fixtures
    client, cards, audit, upstream, monkeypatch, seen_by
):
    """``ref`` on a stage record is what events and polls find the attempt by."""
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    upstream.overrides[INGEST] = (200, TASK)
    key = _built(client, upstream)
    act(client, key, "test")
    entry = _entry(cards, key, "test")
    assert (entry["ref"], entry["build_ref"]) == ("spec", BRANCH)

    if seen_by == "event":
        body = {"id": "ev-test", "correlation_key": "task-7", "service": "tfactory"}
        body |= {"task_id": "spec", "status": "completed", "outcome": "success"}
        assert client.post("/api/events", json=body).status_code == 200
    else:
        row = {"correlation_key": "task-7", "spec_id": "spec", "project_id": "FCT"}
        row |= {"status": "completed"}
        row["updated_at"] = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
        adapter = TFactoryAdapter("http://upstream.invalid")
        adapter._get_json = lambda _path: [row]
        card_ops.settle_polled(
            cards, audit, adapter.list_items(), endpoint="poll", transport=upstream.transport()
        )

    assert _entry(cards, key, "test")["status"] == "done"


def test_a_card_with_no_code_run_can_be_stopped_and_re_run(client, cards, upstream):
    """No branch is named for it, so its earlier test is as good as ever."""
    upstream.overrides[INGEST] = (200, TASK)
    key = _card(client)["card_key"]
    cards.update(key, {"correlation_key": "task-7", "stage_runs": {"code": {"status": "done"}}})
    act(client, key, "test")
    upstream.fail_at("/api/tasks/FCT:spec/stop", 404)
    stop(client, key, _entry(cards, key, "test"), "test")
    _relay_done(cards, key, "test")
    assert mark(client, cards, key)["outcome"] == "stopped"
    _relay_done(cards, key, "test")
    upstream.overrides[INGEST] = (409, {"detail": "spec already exists"})
    upstream.overrides[RECOVER_PATH] = (200, RECOVERED)

    assert act(client, key, "test").json()["stage"]["reran"] is True
    assert RECOVER_PATH in upstream.paths

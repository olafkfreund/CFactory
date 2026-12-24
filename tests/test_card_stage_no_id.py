"""Stages that cannot be stopped or re-run say what to do, or have a way out (#702)."""

# ruff: noqa: F811 — the imported fixtures are the test arguments
from __future__ import annotations

import pytest
from test_card_stage_actions import (  # noqa: F401 - fixtures
    PLAN_DOOR,
    _age_first_stop,
    _card,
    _coded,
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
INGEST = "/api/specs/ingest"
RECOVER = "/api/tasks/FCT:spec/recover"
BY_HAND = (
    "If TFactory already has a task for this card, open it there; only if it is not"
    " running and its report is no longer needed, delete it and press Test again"
)


def _without_ids(cards, key: str, stage: str, *drop: str) -> None:
    entry = {k: v for k, v in _entry(cards, key, stage).items() if k not in drop}
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, stage: entry}})


def test_a_plan_sent_before_673_is_discarded_by_its_ref(client, cards, upstream):
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "plan")
    _without_ids(cards, key, "plan", "upstream_id", "listed_id")

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert answer["outcome"] == "stopped"
    assert upstream.paths == [PLAN_DOOR, SESSION, f"{SESSION}/discard"]


@pytest.mark.parametrize(
    ("stage", "tier", "says"),
    [("plan", "hard", "Discard it in PFactory"), ("code", "low", "task in AIFactory")],
)
def test_a_run_with_no_id_says_what_to_do(  # noqa: PLR0913 - fixtures
    client, cards, upstream, stage, tier, says
):
    key = _card(client, tier=tier)["card_key"]
    act(client, key, stage)
    _without_ids(cards, key, stage, "upstream_id", "listed_id", "ref")
    sent = len(upstream.paths)

    answer = stop(client, key, _entry(cards, key, stage), stage)

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "no_upstream_id")
    assert says in answer["detail"]
    assert len(upstream.paths) == sent
    assert _entry(cards, key, stage)["status"] == "stopping"


@pytest.mark.parametrize(
    ("stage", "tier", "drop"),
    [
        ("code", None, ("upstream_id",)),
        ("plan", "hard", ("upstream_id", "listed_id", "ref")),
    ],
)
def test_a_code_or_plan_run_with_no_id_is_never_marked(client, cards, stage, tier, drop):
    key = _card(client, **({"tier": tier} if tier else {}))["card_key"]
    act(client, key, stage)
    _without_ids(cards, key, stage, *drop)
    stop(client, key, _entry(cards, key, stage), stage)
    _relay_done(cards, key, stage)
    old = {**_entry(cards, key, stage), "stop_requested_at": "2020-01-01T00:00:00+00:00"}
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, stage: old}})

    answer = mark(client, cards, key, stage)

    assert "only a test run" in answer["detail"]
    assert _entry(cards, key, stage)["status"] == "stopping"


def test_a_test_run_with_no_id_is_marked_only_after_the_wait(client, cards):
    key, _ = _test_dispatched(client, cards)
    _without_ids(cards, key, "test", "upstream_id")
    first = stop(client, key, _entry(cards, key, "test"), "test")
    assert "mark the test ended" in first["detail"]
    _relay_done(cards, key, "test")

    early = mark(client, cards, key)
    assert "15 minutes" in early["detail"]
    assert _entry(cards, key, "test")["status"] == "stopping"

    _relay_done(cards, key, "test")
    _age_first_stop(cards, key)
    late = mark(client, cards, key)

    assert late["outcome"] == "stopped"
    assert _entry(cards, key, "test")["marked_ended"] is True
    assert late["detail"] == "marked ended, not confirmed"


def _stopped(client, cards, upstream) -> str:
    upstream.overrides[INGEST] = (200, {"task_id": "spec", "workspace_project_id": "FCT"})
    key, entry = _test_dispatched(client, cards)
    stop(client, key, entry, "test")
    _relay_done(cards, key, "test")
    upstream.overrides[INGEST] = (409, {"detail": "spec_dir already exists"})
    return key


@pytest.mark.parametrize(
    "refusal",
    [
        (409, {"detail": "Task is already active"}),
        (200, {"data": {"recovered": True, "autoRestarted": False}}),
    ],
)
def test_a_refused_recover_says_what_to_do(client, cards, upstream, refusal):
    key = _stopped(client, cards, upstream)
    upstream.overrides[RECOVER] = refusal

    act(client, key, "test")

    detail = _entry(cards, key, "test")["detail"]
    assert BY_HAND in detail
    assert "TFactory did not re-run the earlier task" in detail


@pytest.mark.parametrize("path", [RECOVER, INGEST])
@pytest.mark.parametrize("code", [0, 503])
def test_a_lost_answer_does_not_advise_deleting(client, cards, upstream, code, path):
    key = _stopped(client, cards, upstream)
    upstream.fail_at(path, code)

    act(client, key, "test")

    assert "delete it" not in _entry(cards, key, "test")["detail"]


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ({"detail": "spec_dir already exists"}, "(TFactory: spec_dir already exists)"),
        ({"detail": {"reason": "exists"}}, "HTTP 409. If"),
        ({"detail": " "}, "HTTP 409. If"),
        ("conflict", "HTTP 409. If"),
    ],
)
def test_a_409_for_a_run_never_sent_says_what_to_do(client, cards, upstream, body, said):
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")
    upstream.overrides[INGEST] = (409, body)

    act(client, key, "test")

    detail = _entry(cards, key, "test")["detail"]
    assert said in detail
    assert BY_HAND in detail


def test_a_409_after_the_card_text_changed_says_what_to_do(client, cards, upstream):
    key = _stopped(client, cards, upstream)
    cards.update(key, {"title": "Another title", "body": "Another body"})

    act(client, key, "test")

    assert RECOVER not in upstream.paths
    assert BY_HAND in _entry(cards, key, "test")["detail"]


def _marked_without(client, cards, upstream, *drop: str) -> str:
    """A test run lacking ``drop``, stopped and marked; TFactory keeps its workspace."""
    key, _ = _test_dispatched(client, cards)
    _without_ids(cards, key, "test", *drop)
    stop(client, key, _entry(cards, key, "test"), "test")
    _relay_done(cards, key, "test")
    _age_first_stop(cards, key)
    if _entry(cards, key, "test")["status"] != "stopped":
        upstream.fail_at("/api/tasks/FCT:spec/stop", 503)
        assert mark(client, cards, key)["outcome"] == "stopped"
    _relay_done(cards, key, "test")
    upstream.overrides[INGEST] = (409, {"detail": "spec_dir already exists"})
    return key


@pytest.mark.parametrize("drop", ["upstream_id", "upstream_project"])
def test_a_409_after_an_unnamed_run_says_what_to_do(client, cards, upstream, drop):
    upstream.overrides[INGEST] = (200, {"task_id": "spec", "workspace_project_id": "FCT"})
    key = _marked_without(client, cards, upstream, drop)

    for _ in range(2):  # the second press reads it from the history
        act(client, key, "test")
        detail = _entry(cards, key, "test")["detail"]
        assert "spec_dir already exists" in detail
        assert BY_HAND in detail
    assert RECOVER not in upstream.paths


@pytest.mark.parametrize("marked", [True, False])
def test_an_older_test_is_not_recovered_past_an_unnamed_one(client, cards, upstream, marked):
    upstream.overrides[INGEST] = (200, {"task_id": "spec", "workspace_project_id": "FCT"})
    key = _stopped(client, cards, upstream)
    upstream.overrides[INGEST] = (200, {"status": "queued"})  # an answer with no task id
    act(client, key, "test")
    assert not _entry(cards, key, "test").get("upstream_id")
    if marked:
        stop(client, key, _entry(cards, key, "test"), "test")
        _relay_done(cards, key, "test")
        _age_first_stop(cards, key)
        assert mark(client, cards, key)["outcome"] == "stopped"
        _relay_done(cards, key, "test")
    else:  # as a report of failure leaves it
        failed = {**_entry(cards, key, "test"), "status": "failed"}
        cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, "test": failed}})
    upstream.overrides[INGEST] = (409, {"detail": "spec_dir already exists"})
    sent = upstream.paths.count(RECOVER)

    act(client, key, "test")

    assert upstream.paths.count(RECOVER) == sent
    assert BY_HAND in _entry(cards, key, "test")["detail"]

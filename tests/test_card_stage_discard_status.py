"""A plan is discarded only in the status that was read (#706, PFactory#1271)."""

# ruff: noqa: F811 - the fixtures are imported from the stage-action tests

from __future__ import annotations

import pytest
from test_card_stage_actions import (  # noqa: F401 - fixtures
    PLAN_DOOR,
    _entry,
    _relay_done,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    items,
    stop,
    upstream,
)
from test_card_stage_rerun import DISCARD, SESSION, _planned


def _mismatch(status: str) -> tuple[int, dict]:
    """PFactory's 409 for a session that moved on after it was read."""
    detail = {
        "code": "status_mismatch",
        "message": f"session 'task-7' is '{status}', not 'ingested'",
        "status": status,
        "expected_status": "ingested",
    }
    return 409, {"detail": detail}


def _invalid(kind: str, msg: str, field: str = "expected_status") -> tuple[int, dict]:
    """PFactory's 422 about one body field, as FastAPI writes it."""
    loc = ["body", field]
    return 422, {"detail": [{"type": kind, "loc": loc, "msg": msg, "input": "ingested"}]}


def _stop(client, cards, upstream, answer) -> tuple[str, dict]:
    key = _planned(client, cards)
    upstream.overrides[DISCARD] = answer
    return key, stop(client, key, _entry(cards, key, "plan"), "plan")


class _OlderPFactory:
    """A strict PFactory without ``stop_run``: 422 for it, ``then`` for the rest."""

    def __init__(self, upstream, then: tuple[int, dict] | None = None) -> None:
        self.upstream, self.then = upstream, then
        self.answers: dict[str, tuple[int, dict]] = {}

    def get(self, path, default=None):
        if path == DISCARD and "stop_run" in self.upstream.calls[-1][1]:
            return _invalid("extra_forbidden", "Extra inputs are not permitted", "stop_run")
        if path == DISCARD and self.then:
            return self.then
        return self.answers.get(path, default)


def test_the_stop_asks_pfactory_to_end_the_run(client, cards, upstream):
    key = _planned(client, cards)

    stop(client, key, _entry(cards, key, "plan"), "plan")

    sent = upstream.payload_for(DISCARD)
    assert sent["stop_run"] is True
    assert "expected_status" not in sent
    assert upstream.paths == [PLAN_DOOR, SESSION, DISCARD]


def test_an_older_pfactory_is_sent_the_status_just_read(client, cards, upstream):
    key = _planned(client, cards)
    upstream.overrides = _OlderPFactory(upstream)
    upstream.overrides.answers[SESSION] = (200, {"session_id": "task-7", "status": "processed"})

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert answer["outcome"] == "stopped"
    assert upstream.paths == [PLAN_DOOR, SESSION, DISCARD, DISCARD]
    sent = upstream.payload_for(DISCARD)
    assert sent["expected_status"] == "processed"
    assert "stop_run" not in sent


def test_a_pfactory_without_either_field_is_told_to_update(client, cards, upstream):
    key = _planned(client, cards)
    upstream.overrides = _OlderPFactory(
        upstream, _invalid("extra_forbidden", "Extra inputs are not permitted")
    )

    answer = stop(client, key, _entry(cards, key, "plan"), "plan")

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert "update PFactory" in answer["detail"]
    assert upstream.paths == [PLAN_DOOR, SESSION, DISCARD, DISCARD]


def test_a_new_plan_attempt_has_its_own_session(client, cards, upstream):
    key = _planned(client, cards)
    assert stop(client, key, _entry(cards, key, "plan"), "plan")["outcome"] == "stopped"
    _relay_done(cards, key, "plan")
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "task-8", "status": "ingested"})
    assert act(client, key, "plan").json()["stage"]["dispatched"] is True

    stop(client, key, _entry(cards, key, "plan"), "plan")

    assert upstream.paths[-1] == "/api/plan/sessions/task-8/discard"


@pytest.mark.parametrize("now", ["approved", "emitted"])
def test_a_plan_accepted_after_the_read_is_kept(client, cards, upstream, now):
    key, answer = _stop(client, cards, upstream, _mismatch(now))

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert answer["detail"] == f"the plan is already {now}; PFactory keeps it"
    assert _entry(cards, key, "plan")["status"] == "dispatched"


def test_a_plan_discarded_after_the_read_is_stopped(client, cards, audit, upstream):
    key, answer = _stop(client, cards, upstream, _mismatch("discarded"))

    assert (answer["outcome"], answer["reason"]) == ("stopped", None)
    assert _entry(cards, key, "plan")["status"] == "stopped"
    (entry,) = (r for r in audit.list() if r.kind == "stop_card_stage")
    assert (entry.status_code, entry.ok) == (409, True)


def test_a_plan_that_moved_on_is_not_stopped_and_can_be_stopped_again(client, cards, upstream):
    key, answer = _stop(client, cards, upstream, _mismatch("processing"))

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert "now processing" in answer["detail"]
    assert "stop again" in answer["detail"]
    assert _entry(cards, key, "plan")["status"] == "dispatched"
    del upstream.overrides[DISCARD]
    assert stop(client, key, _entry(cards, key, "plan"), "plan")["outcome"] == "stopped"


def test_an_older_pfactory_is_named_and_never_asked_without_the_status(client, cards, upstream):
    refused = _invalid("extra_forbidden", "Extra inputs are not permitted")
    key, answer = _stop(client, cards, upstream, refused)

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert "update PFactory" in answer["detail"]
    assert _entry(cards, key, "plan")["status"] == "dispatched"
    assert upstream.paths == [PLAN_DOOR, SESSION, DISCARD]


def test_a_422_with_more_than_the_unknown_field_is_not_retried(client, cards, upstream):
    unknown = _invalid("extra_forbidden", "Extra inputs are not permitted", "stop_run")
    other = _invalid("missing", "Field required", "actor")
    mixed = (422, {"detail": unknown[1]["detail"] + other[1]["detail"]})

    _key, answer = _stop(client, cards, upstream, mixed)

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")
    assert upstream.paths == [PLAN_DOOR, SESSION, DISCARD]


@pytest.mark.parametrize(
    ("kind", "field"),
    [("literal_error", "expected_status"), ("extra_forbidden", "actor")],
)
def test_another_422_is_not_blamed_on_an_older_pfactory(client, cards, upstream, kind, field):
    _key, answer = _stop(client, cards, upstream, _invalid(kind, "refused", field))

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")

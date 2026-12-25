"""A plan is discarded only in the status that was read (#706, PFactory#1271)."""

from __future__ import annotations

import pytest
from test_card_stage_actions import (  # noqa: F401 - fixtures
    PLAN_DOOR,
    _entry,
    _restore_keystore,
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


def test_the_discard_names_the_status_just_read(client, cards, upstream):
    key = _planned(client, cards)
    upstream.overrides[SESSION] = (200, {"session_id": "task-7", "status": "processed"})

    stop(client, key, _entry(cards, key, "plan"), "plan")

    assert upstream.payload_for(DISCARD)["expected_status"] == "processed"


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


@pytest.mark.parametrize(
    ("kind", "field"),
    [("literal_error", "expected_status"), ("extra_forbidden", "actor")],
)
def test_another_422_is_not_blamed_on_an_older_pfactory(client, cards, upstream, kind, field):
    _key, answer = _stop(client, cards, upstream, _invalid(kind, "refused", field))

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")

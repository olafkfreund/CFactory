"""A plan that waits for approval can be changed, card first, then the plan (#723)."""

# ruff: noqa: F811, ARG001, PLR0913 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cfactory import card_intake, card_ops
from cfactory.access import TENANT_ACCESS, CardAccess
from cfactory.card_ops import AuditContext
from cfactory.config import get_settings
from fastapi import HTTPException
from test_card_stage_actions import (  # noqa: F401 - fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    call_mcp,
    cards,
    client,
    items,
    stop,
    upstream,
)

SESSION = "/api/plan/sessions/task-7"
PROCESS = f"{SESSION}/process"
DISCARD = f"{SESSION}/discard"
WAITING = {
    "session_id": "task-7",
    "status": "processed",
    "plan_version": "v1",
    "plan": {
        "title": "A card",
        "description": "Old plan text",
        "criteria": [{"id": "AC1", "text": "It works"}],
        "raw_text": "# A card",
    },
}
PLANNED = {**WAITING, "plan_version": "v2"}


def _waiting(client, cards, upstream, **fields) -> str:
    """A card whose plan waits for approval."""
    key = _card(client, tier="hard", **fields)["card_key"]
    act(client, key, "plan")
    upstream.overrides[SESSION] = (200, WAITING)
    upstream.overrides[PROCESS] = (200, PLANNED)
    upstream.calls.clear()
    return key


def _reserve(cards, key: str, **over) -> tuple[str | None, dict | None]:
    entry = _entry(cards, key, "plan")
    names = {
        "run_id": entry.get("run_id"),
        "expected_revision": entry.get("revision"),
        "repository_id": entry.get("repository_id"),
    }
    return card_intake.reserve_revise(cards, cards.get(key), **{**names, **over})


def _set(cards, key: str, **fields) -> None:
    def write(runs):
        runs["plan"] = {**runs["plan"], **fields}
        return runs, {}

    cards.update_stage_runs(key, write)


# ── the reservation ────────────────────────────────────────────────────


def test_a_reservation_raises_the_revision_and_is_given_back(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    before = _entry(cards, key, "plan")

    reason, held = _reserve(cards, key)

    assert reason is None
    assert held["revision"] == before["revision"] + 1
    assert held["status"] == "dispatched"
    card_intake.release_revise(cards, key, held["revising"]["id"])
    after = _entry(cards, key, "plan")
    assert "revising" not in after
    assert after == {**before, "revision": held["revision"]}


@pytest.mark.parametrize(
    ("stored", "named", "reason"),
    [
        ({}, {"run_id": "other"}, "run_not_found"),
        ({}, {"run_id": None}, "run_not_found"),
        ({}, {"repository_id": True}, "run_not_found"),
        ({}, {"expected_revision": 99}, "revision_mismatch"),
        ({"revision": 1}, {"expected_revision": True}, "revision_mismatch"),
        ({"status": "done"}, {}, "already_terminal"),
        ({"status": "failed"}, {}, "already_terminal"),
        ({"status": "stopped"}, {}, "already_terminal"),
        ({"status": "stopping"}, {}, "stop_in_progress"),
        ({"status": "queued"}, {}, "not_waiting"),
        ({"upstream_id": None, "listed_id": None, "ref": None}, {}, "no_upstream_id"),
    ],
)
def test_only_the_named_waiting_attempt_is_reserved(client, cards, upstream, stored, named, reason):
    key = _waiting(client, cards, upstream)
    _set(cards, key, **stored)
    before = _entry(cards, key, "plan")
    assert _reserve(cards, key, **named) == (reason, None)
    assert _entry(cards, key, "plan") == before


def test_an_earlier_attempt_is_over(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    _set(cards, key, history=[{**_entry(cards, key, "plan"), "run_id": "earlier"}])
    assert _reserve(cards, key, run_id="earlier") == ("already_terminal", None)


def test_a_second_revise_and_a_stop_wait_for_the_first(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    before = _entry(cards, key, "plan")
    _, held = _reserve(cards, key)

    assert _reserve(cards, key) == ("revise_in_progress", None)
    run = client.get(f"/api/cards/{key}/stages/plan/runs/{held['run_id']}").json()
    assert "revising" not in run
    for entry in (before, held):  # whichever revision the person read
        answer = stop(client, key, entry, "plan")
        assert (answer["outcome"], answer["reason"]) == ("refused", "revise_in_progress")
    assert DISCARD not in upstream.paths


def test_a_stop_that_came_first_wins(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    upstream.overrides[DISCARD] = (502, {})
    stop(client, key, _entry(cards, key, "plan"), "plan")
    assert _reserve(cards, key) == ("stop_in_progress", None)


def test_a_marker_left_by_a_killed_process_ends(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    old = datetime.now(UTC) - timedelta(seconds=card_intake._REVISE_LEASE_S + 1)
    _set(cards, key, revising={"id": "gone", "at": old.isoformat()})
    reason, held = _reserve(cards, key)
    assert reason is None
    card_intake.release_revise(cards, key, "gone")  # the first one, late
    assert _entry(cards, key, "plan")["revising"] == held["revising"]


def test_a_release_keeps_a_result_that_came_meanwhile(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    _, held = _reserve(cards, key)
    _set(cards, key, status="done", detail="completed")
    card_intake.release_revise(cards, key, held["revising"]["id"])
    after = _entry(cards, key, "plan")
    assert (after["status"], after["detail"]) == ("done", "completed")
    assert "revising" not in after


def test_a_hold_does_not_go_into_the_history():
    stored = {"run_id": "a", "status": "failed", "revising": {"id": "x", "at": ""}}
    merged = card_intake._merge_run(stored, {"run_id": "b", "status": "queued"})
    assert merged["history"] == [{"run_id": "a", "status": "failed"}]


# ── the calls to PFactory ──────────────────────────────────────────────


def _send(cards, key: str, transport) -> dict:
    return card_intake.send_revision(
        cards.get(key),
        _entry(cards, key, "plan"),
        "v1",
        settings=get_settings(),
        transport=transport,
    )


def test_the_cards_text_is_sent_over_the_version_that_was_read(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    result = _send(cards, key, upstream.transport())
    assert (result["outcome"], result["plan_version"]) == ("revised", "v2")
    assert upstream.payload_for(PROCESS) == {
        "text": card_intake._brief(cards.get(key)),
        "expected_version": "v1",
    }


@pytest.mark.parametrize(
    ("code", "body", "outcome"),
    [
        (200, PLANNED, "revised"),
        (200, {**PLANNED, "success": False}, "unconfirmed"),
        (200, {**PLANNED, "status": "failed"}, "unconfirmed"),
        (200, {**PLANNED, "plan_version": None}, "unconfirmed"),
        (200, {**PLANNED, "plan_version": ""}, "unconfirmed"),
        (200, [], "unconfirmed"),
        (409, {"detail": {"code": "plan_mismatch", "status": "approved"}}, "card_only"),
        (409, {"detail": {"code": "other"}}, "unconfirmed"),
        (409, {"detail": "held by a run"}, "unconfirmed"),
        (400, {"detail": "no acceptance criteria found"}, "unconfirmed"),
        (422, {"detail": [{"type": "extra_forbidden"}]}, "unconfirmed"),
        (500, {}, "unconfirmed"),
        (502, {}, "unconfirmed"),
    ],
)
def test_only_a_clear_answer_is_a_revised_plan(client, cards, upstream, code, body, outcome):
    key = _waiting(client, cards, upstream)
    upstream.overrides[PROCESS] = (code, body)
    assert _send(cards, key, upstream.transport())["outcome"] == outcome
    assert upstream.paths.count(PROCESS) == 1  # never sent twice


@pytest.mark.parametrize("answer", ["time-out", "text"])
def test_no_answer_is_unconfirmed(client, cards, upstream, answer):
    key = _waiting(client, cards, upstream)

    def handler(request):
        if answer == "time-out":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, text="<html>")

    assert _send(cards, key, httpx.MockTransport(handler))["outcome"] == "unconfirmed"


@pytest.mark.parametrize(
    ("code", "body"), [(500, {}), (404, {}), (200, []), (200, {"status": ""}), (200, {})]
)
def test_an_unreadable_plan_is_not_a_plan(client, cards, upstream, code, body):
    key = _waiting(client, cards, upstream)
    upstream.overrides[SESSION] = (code, body)
    found = card_intake.read_plan(
        cards.get(key),
        _entry(cards, key, "plan"),
        settings=get_settings(),
        transport=upstream.transport(),
    )
    assert found is None


def test_the_version_covers_the_plan_and_the_card():
    version = card_intake.card_plan_version
    assert version("v1", "text") == version("v1", "text")
    seen = {version("v1", "text"), version("v2", "text"), version("v1", "other")}
    seen |= {version("v1", None), version("v1", ""), version("v1t", "ext")}
    seen |= {version("v1", "text", "o/r#1"), version("v1", "text", "o/r#2")}
    assert len(seen) == 8
    assert version(None, "text") is version("", "text") is None


# ── both together: the card, then the plan ─────────────────────────────

NEW = "New text\n\n- [ ] It works better"


def _read(cards, key: str, upstream, access=TENANT_ACCESS, **over) -> dict:
    entry = _entry(cards, key, "plan")
    names = {"repository_id": entry.get("repository_id"), "run_id": entry["run_id"], **over}
    return card_ops.get_card_plan(
        cards, key, transport=upstream.transport(), access=access, **names
    )


def _revise(cards, audit, key: str, upstream, plan: dict, access=TENANT_ACCESS, **over) -> dict:
    named = {
        "repository_id": plan["repository_id"],
        "run_id": plan["run_id"],
        "expected_revision": plan["revision"],
        "expected_version": plan["version"],
        "description": NEW,
        "transport": upstream.transport(),
    }
    ctx = AuditContext(audit=audit, actor="olaf")
    return card_ops.revise_card_plan(cards, ctx, key, access=access, **{**named, **over})


def _during(upstream, path: str, action) -> httpx.MockTransport:
    """Run ``action`` while PFactory works on ``path``."""
    inner = upstream.transport()

    def handler(request):
        if request.url.path == path:
            action()
        return inner.handler(request)

    return httpx.MockTransport(handler)


def test_the_read_answers_the_plan_and_the_cards_text(client, cards, upstream):
    key = _waiting(client, cards, upstream, description="Card text")
    plan = _read(cards, key, upstream)
    assert plan["plan"] == {
        "status": "processed",
        "title": "A card",
        "description": "Old plan text",
        "criteria": WAITING["plan"]["criteria"],
    }
    assert plan["card_description"] == "Card text"
    assert (plan["revisable"], plan["reason"]) == (True, None)
    assert upstream.paths == [SESSION]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ((500, {}), "plan_unreadable"),
        ((200, {**WAITING, "status": "approved"}), "not_waiting"),
        ((200, {**WAITING, "status": "rejected"}), "not_waiting"),
        ((200, {**WAITING, "plan_version": None}), "pfactory_too_old"),
    ],
)
def test_a_plan_that_cannot_be_revised_is_left_alone(
    client, cards, audit, upstream, answer, reason
):
    key = _waiting(client, cards, upstream, description="Card text")
    good = _read(cards, key, upstream)
    upstream.overrides[SESSION] = answer
    plan = _read(cards, key, upstream)
    assert (plan["revisable"], plan["reason"]) == (False, reason)

    result = _revise(cards, audit, key, upstream, good)

    assert (result["outcome"], result["reason"]) == ("refused", reason)
    assert result["card_updated"] is False
    assert cards.get(key).description == "Card text"
    assert PROCESS not in upstream.paths
    assert "revising" not in _entry(cards, key, "plan")


def test_a_card_linked_to_another_issue_after_the_read_is_refused(client, cards, audit, upstream):
    """The text goes to that issue too, and nobody agreed to that one."""
    key = _waiting(client, cards, upstream, description="Card text")
    plan = _read(cards, key, upstream)
    cards.update(key, {"issue_ref": "o/r#9"})

    result = _revise(cards, audit, key, upstream, plan)

    assert (result["outcome"], result["reason"]) == ("refused", "version_mismatch")
    assert cards.get(key).description == "Card text"
    assert PROCESS not in upstream.paths


def test_a_revise_changes_the_card_and_then_the_plan(client, cards, audit, upstream):
    key = _waiting(client, cards, upstream, description="Card text")
    plan = _read(cards, key, upstream)

    result = _revise(cards, audit, key, upstream, plan)

    assert (result["outcome"], result["card_updated"]) == ("revised", True)
    card = cards.get(key)
    assert card.description == NEW
    assert upstream.payload_for(PROCESS)["text"] == card_intake._brief(card)
    entry = _entry(cards, key, "plan")
    assert entry["status"] == "dispatched"
    assert (result["revision"], "revising" in entry) == (entry["revision"], False)
    upstream.overrides[SESSION] = (200, PLANNED)
    assert _read(cards, key, upstream)["version"] == result["version"] != plan["version"]
    (row,) = (r for r in audit.list() if r.kind == "revise_card_plan")
    assert (row.ok, row.status_code, row.actor) == (True, 200, "olaf")


@pytest.mark.parametrize("over", [{"expected_version": "old"}, {"expected_version": None}])
def test_another_version_changes_nothing(client, cards, audit, upstream, over):
    key = _waiting(client, cards, upstream)
    before = cards.get(key).description
    result = _revise(cards, audit, key, upstream, _read(cards, key, upstream), **over)
    assert (result["outcome"], result["reason"]) == ("refused", "version_mismatch")
    assert cards.get(key).description == before
    assert PROCESS not in upstream.paths
    (row,) = (r for r in audit.list() if r.kind == "revise_card_plan")
    assert (row.ok, row.status_code) == (False, 0)  # the hold raised the revision


@pytest.mark.parametrize("text", ["", "  \n", None, 5])
def test_a_blank_text_is_refused(client, cards, audit, upstream, text):
    key = _waiting(client, cards, upstream)
    result = _revise(cards, audit, key, upstream, _read(cards, key, upstream), description=text)
    assert (result["outcome"], result["reason"]) == ("refused", "blank_description")


def test_a_card_without_a_description_can_be_revised(client, cards, audit, upstream):
    key = _waiting(client, cards, upstream)
    cards.update(key, {"description": None})
    result = _revise(cards, audit, key, upstream, _read(cards, key, upstream))
    assert (result["outcome"], cards.get(key).description) == ("revised", NEW)


@pytest.mark.parametrize("change", [{"description": "Theirs"}, {"issue_ref": "o/r#9"}])
def test_a_card_changed_before_the_write_is_kept(client, cards, audit, upstream, change):
    key = _waiting(client, cards, upstream, description="Card text")
    plan = _read(cards, key, upstream)
    push = card_ops._push_description

    def race(*args):
        result = push(*args)
        cards.update(key, change)
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(card_ops, "_push_description", race)
        result = _revise(cards, audit, key, upstream, plan)

    assert (result["outcome"], result["reason"]) == ("refused", "description_conflict")
    assert cards.get(key).description == change.get("description", "Card text")
    assert PROCESS not in upstream.paths


def _issue(monkeypatch, action):
    """The card's issue: ``action`` stands in for the write to the git host."""
    monkeypatch.setattr(card_ops, "maybe_push_description", action)


def test_the_text_the_git_host_saved_is_the_text_that_is_planned(
    client, cards, audit, upstream, monkeypatch
):
    key = _waiting(client, cards, upstream)
    plan = _read(cards, key, upstream)
    _issue(monkeypatch, lambda *_a, **_k: {"written": True, "description": "As the host saved"})
    result = _revise(cards, audit, key, upstream, plan)
    assert result["outcome"] == "revised"
    assert cards.get(key).description == "As the host saved"
    assert "As the host saved" in upstream.payload_for(PROCESS)["text"]


def test_a_card_changed_after_the_issue_write_is_unconfirmed(
    client, cards, audit, upstream, monkeypatch
):
    key = _waiting(client, cards, upstream)
    plan = _read(cards, key, upstream)

    def write(*_args, **_kwargs):
        cards.update(key, {"description": "Theirs"})
        return {"written": True, "description": NEW}

    _issue(monkeypatch, write)
    result = _revise(cards, audit, key, upstream, plan)
    assert (result["outcome"], result["card_updated"]) == ("unconfirmed", None)
    assert "issue body was written" in result["detail"]
    assert cards.get(key).description == "Theirs"
    assert PROCESS not in upstream.paths


def test_a_card_deleted_after_the_issue_write_is_unconfirmed(
    client, cards, audit, upstream, monkeypatch
):
    key = _waiting(client, cards, upstream)
    plan = _read(cards, key, upstream)

    def write(*_args, **_kwargs):
        cards.delete(key)
        return {"written": True, "description": NEW}

    _issue(monkeypatch, write)
    result = _revise(cards, audit, key, upstream, plan)
    assert (result["outcome"], result["card_updated"]) == ("unconfirmed", None)
    assert "issue body was written" in result["detail"]
    assert [r.ok for r in audit.list() if r.kind == "revise_card_plan"] == [False]


@pytest.mark.parametrize(
    ("code", "outcome", "updated"),
    [
        ("description_conflict", "refused", False),
        ("description_not_saved", "unconfirmed", None),  # the answer may be lost
    ],
)
def test_an_issue_that_was_not_saved_stops_the_revise(
    client, cards, audit, upstream, monkeypatch, code, outcome, updated
):
    key = _waiting(client, cards, upstream, description="Card text")
    plan = _read(cards, key, upstream)

    def fail(*_args, **_kwargs):
        raise card_ops.DescriptionNotSavedError(code, "said")

    _issue(monkeypatch, fail)
    result = _revise(cards, audit, key, upstream, plan)
    assert (result["outcome"], result["card_updated"]) == (outcome, updated)
    assert (result["reason"], result["detail"]) == (code, "said")
    assert cards.get(key).description == "Card text"
    assert PROCESS not in upstream.paths
    assert "revising" not in _entry(cards, key, "plan")


def test_a_plan_approved_during_the_send_is_told(client, cards, audit, upstream):
    key = _waiting(client, cards, upstream)
    plan = _read(cards, key, upstream)
    mismatch = {"code": "plan_mismatch", "status": "approved", "message": "m"}
    upstream.overrides[PROCESS] = (409, {"detail": mismatch})
    result = _revise(cards, audit, key, upstream, plan)
    assert (result["outcome"], result["reason"]) == ("card_only", "plan_mismatch")
    assert (result["card_updated"], result["version"]) == (True, None)
    assert cards.get(key).description == NEW
    (row,) = (r for r in audit.list() if r.kind == "revise_card_plan")
    assert (row.ok, row.status_code) == (False, 409)


def test_the_same_text_is_only_sent_to_the_plan(client, cards, audit, upstream, monkeypatch):
    key = _waiting(client, cards, upstream)
    upstream.overrides[PROCESS] = (502, {})
    first = _revise(cards, audit, key, upstream, _read(cards, key, upstream))
    assert (first["outcome"], first["card_updated"]) == ("unconfirmed", True)
    saved = cards.get(key)
    upstream.overrides[PROCESS] = (200, PLANNED)
    monkeypatch.setattr(card_ops, "_push_description", None)  # a call would fail

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(cards), "update", None)
        second = _revise(cards, audit, key, upstream, _read(cards, key, upstream))

    assert second["outcome"] == "revised"
    assert cards.get(key).description == saved.description


def test_a_hold_that_ran_out_sends_nothing(client, cards, audit, upstream, monkeypatch):
    key = _waiting(client, cards, upstream)
    plan = _read(cards, key, upstream)
    monkeypatch.setattr(card_intake, "_REVISE_LEASE_S", 10)  # less than one send
    result = _revise(cards, audit, key, upstream, plan)
    assert (result["outcome"], result["reason"]) == ("refused", "description_conflict")
    assert PROCESS not in upstream.paths


@pytest.mark.parametrize("grants", [False, True])
def test_a_revise_starts_no_build_and_makes_no_issue(client, cards, audit, upstream, grants):
    key = _waiting(client, cards, upstream)
    cards.update(key, {"tier": "low", "status": "ready", "project_id": "p"})
    access = CardAccess(mode="grants", roles={"p": "member"}) if grants else TENANT_ACCESS
    plan = _read(cards, key, upstream, access)
    if grants:  # a card with no connected repository may not be written in this mode
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(type(cards), "git_target_for_card", lambda *_a, **_k: None)
            result = _revise(cards, audit, key, upstream, plan, access)
    else:
        result = _revise(cards, audit, key, upstream, plan, access)
    assert result["outcome"] == "revised"
    assert upstream.paths == [SESSION, SESSION, PROCESS]
    card = cards.get(key)
    assert (card.status, card.issue_ref) == ("ready", None)
    assert set(card.stage_runs) == {"plan"}


def test_who_may_read_and_revise(client, cards, audit, upstream):
    key = _waiting(client, cards, upstream)
    cards.update(key, {"project_id": "p"})
    viewer = CardAccess(mode="grants", roles={"p": "viewer"})
    stranger = CardAccess(mode="grants", roles={"other": "admin"})
    plan = _read(cards, key, upstream, viewer)
    upstream.calls.clear()
    before = _entry(cards, key, "plan")

    with pytest.raises(HTTPException):
        _revise(cards, audit, key, upstream, plan, viewer)
    for call in (
        lambda: _read(cards, key, upstream, stranger),
        lambda: _revise(cards, audit, key, upstream, plan, stranger),
    ):
        with pytest.raises(card_ops.CardNotFoundError):
            call()
    with pytest.raises(card_ops.StageRefusedError):
        _read(cards, key, upstream, repository_id=12345)
    other = _revise(cards, audit, key, upstream, plan, repository_id=12345)
    assert (other["outcome"], other["reason"]) == ("refused", "run_not_found")
    assert upstream.calls == []
    assert _entry(cards, key, "plan") == before


@pytest.mark.parametrize(
    ("status", "phase", "settled"),
    [("processed", "processed", "dispatched"), ("rejected", "review", "failed")],
)
def test_an_event_during_a_revise_keeps_its_result(
    client, cards, audit, upstream, status, phase, settled
):
    key = _waiting(client, cards, upstream)
    plan = _read(cards, key, upstream)
    event = {
        "correlation_key": "pf-task-7",
        "service": "pfactory",
        "task_id": "task-7",
        "status": status,
        "phase": phase,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    seen = _during(upstream, PROCESS, lambda: client.post("/api/events", json=event))
    _revise(cards, audit, key, upstream, plan, transport=seen)
    entry = _entry(cards, key, "plan")
    assert (entry["status"], "revising" in entry) == (settled, False)


# ── REST and MCP ───────────────────────────────────────────────────────


@pytest.mark.parametrize("surface", ["rest", "mcp"])
def test_a_plan_is_read_and_revised_on_both_surfaces(client, cards, upstream, surface):
    key = _waiting(client, cards, upstream)
    run_id = _entry(cards, key, "plan")["run_id"]
    names = {"repository_id": None, "card_key": key, "run_id": run_id}
    read = client.get(f"/api/cards/{key}/plan", params={"run_id": run_id})
    assert read.status_code == 200, read.text
    plan = read.json()
    assert plan == call_mcp(client, "cfactory_get_card_plan", names)
    assert plan["revisable"] is True
    body = {
        "repository_id": None,
        "run_id": run_id,
        "expected_revision": plan["revision"],
        "expected_version": plan["version"],
        "description": NEW,
    }

    def revise(**over) -> dict:
        sent = {**body, **over}
        if surface == "mcp":
            return call_mcp(client, "cfactory_revise_plan", {"card_key": key, **sent})
        answer = client.post(f"/api/cards/{key}/actions/revise-plan", json=sent)
        assert answer.status_code == 200, answer.text
        return answer.json()

    assert revise(repository_id=7)["reason"] == "run_not_found"
    assert revise(description=" ")["reason"] == "blank_description"
    assert revise()["outcome"] == "revised"
    assert cards.get(key).description == NEW
    assert revise()["reason"] == "revision_mismatch"  # the old names stop nothing


def test_an_identity_that_was_left_out_matches_nothing(client, cards, upstream):
    key = _waiting(client, cards, upstream)
    entry = _entry(cards, key, "plan")
    names = {"card_key": key, "run_id": entry["run_id"]}
    assert call_mcp(client, "cfactory_get_card_plan", names)["reason"] == "run_not_found"
    more = {"expected_revision": 1, "expected_version": "v", "description": NEW}
    assert call_mcp(client, "cfactory_revise_plan", {**names, **more})["reason"] == "run_not_found"
    for body in (
        {**more, "run_id": entry["run_id"]},
        {**more, "repository_id": None, "run_id": entry["run_id"], "expected_revision": True},
    ):
        answer = client.post(f"/api/cards/{key}/actions/revise-plan", json=body)
        assert answer.status_code == 422

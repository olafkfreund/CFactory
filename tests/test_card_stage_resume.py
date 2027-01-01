"""#778: Run on a failed card resumes the build instead of paying for a new one."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from cards_harness import CONTRACT, Upstream
from cfactory import card_intake, card_ops, card_scope
from cfactory.adapters.aifactory import AIFactoryAdapter
from cfactory.models import Service, Stage
from cfactory.upstream_ws import parse_upstream_message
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

TASK = "proj-1:001-widget"
LOOKUP = f"/api/tasks/{TASK}"
RECOVER = f"{LOOKUP}/recover"
RUNNING = f"{LOOKUP}/running"
BUILD_DOOR = "/api/tasks/from-issue"
PLAN_DOOR = "/api/plan/sessions/ingest-text"
RESTARTED = {"success": True, "data": {"autoRestarted": True, "newStatus": "in_progress"}}


@pytest.fixture
def upstream():
    up = Upstream(body={"task_id": TASK})
    up.overrides[LOOKUP] = (200, {"id": TASK})
    up.overrides[RECOVER] = (200, RESTARTED)
    return up


def _report(  # noqa: PLR0913 — one per event field
    client: Any,
    cards: Any,
    key: str,
    event_id: str,
    status: str = "completed",
    service: str = "aifactory",
    task: str = TASK,
    **more: str,
) -> None:
    """A completion event on the card's own key."""
    body = {
        "id": event_id,
        "correlation_key": cards.get(key).correlation_key,
        "service": service,
        "task_id": task,
        "status": status,
        **more,
    }
    assert client.post("/api/events", json=body).status_code == 200


def _build_failed(client, cards, **card) -> str:
    """A card whose build AIFactory took and then reported failed."""
    key = str(_card(client, **card)["card_key"])
    act(client, key, "code")
    _report(client, cards, key, "ev-fail", "failed")
    assert (_entry(cards, key)["status"], cards.get(key).status) == ("failed", "blocked")
    return key


def _sent(upstream, path) -> int:
    return int(upstream.paths.count(path))


@pytest.mark.parametrize("action", ["run", "code"])
def test_a_failed_build_is_recovered_not_built_again(client, cards, upstream, action):
    key = _build_failed(client, cards)

    act(client, key, action)

    assert _sent(upstream, BUILD_DOOR) == 1, "a second build was sent"
    assert upstream.payload_for(RECOVER) == {"targetStatus": "backlog", "autoRestart": True}
    entry = _entry(cards, key)
    assert (entry["status"], entry["upstream_id"], entry["resumed"]) == ("dispatched", TASK, True)
    assert cards.get(key).status == "in_progress"


def test_the_old_failure_does_not_fail_the_resumed_build(client, cards):
    key = _build_failed(client, cards)
    act(client, key, "code")

    # Another stage's report reads the same work item, still holding "failed".
    _report(client, cards, key, "ev-other", "generating", "tfactory", "other")
    assert _entry(cards, key)["status"] == "dispatched"

    _report(client, cards, key, "ev-ok")
    assert _entry(cards, key)["status"] == "done"


def test_a_listed_result_finishes_the_resumed_build(client, cards, audit, upstream, monkeypatch):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _build_failed(client, cards)
    act(client, key, "code")
    adapter = AIFactoryAdapter("http://upstream.invalid")
    row = {"id": TASK, "correlation_key": cards.get(key).correlation_key, "status": "done"}
    adapter._get_json = lambda _path: {"tasks": [{**row, "updatedAt": "2099-01-01T00:00:00Z"}]}

    card_ops.settle_polled(
        cards, audit, adapter.list_items(), endpoint="t", transport=upstream.transport()
    )

    assert _entry(cards, key)["status"] == "done"


def test_a_stopped_build_is_resumed(client, cards, upstream):
    key = _card(client)["card_key"]
    act(client, key, "code")
    stop(client, key, _entry(cards, key), "code")
    _report(client, cards, key, "ev-stopped", "failed")
    assert _entry(cards, key)["status"] == "stopped"
    aged = {**_entry(cards, key), "stop_relay_at": "2020-01-01T00:00:00+00:00"}
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, "code": aged}})

    act(client, key, "run")

    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (1, 1)


def _planned_build_failed(client, cards, upstream) -> str:
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "s-1", "status": "ingested"})
    key = str(_card(client, tier="hard")["card_key"])
    act(client, key, "run")
    _report(client, cards, key, "ev-plan", service="pfactory", task="s-1")
    _report(client, cards, key, "ev-fail", "failed")
    assert _entry(cards, key)["status"] == "failed"
    return key


def test_a_gone_task_is_sent_again_with_the_approved_plan(client, cards, upstream):
    key = _planned_build_failed(client, cards, upstream)
    upstream.overrides[LOOKUP] = (404, {"detail": "Task not found"})

    act(client, key, "run")

    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (2, 0)
    assert upstream.payload_for(BUILD_DOOR)["contract"] == CONTRACT


def test_a_planned_card_is_never_built_from_its_text(client, cards, upstream):
    key = _planned_build_failed(client, cards, upstream)
    upstream.overrides[LOOKUP] = (404, {"detail": "Task not found"})
    upstream.overrides["/api/plan/sessions/s-1/emit-contract"] = (503, {"detail": "down"})

    act(client, key, "run")

    assert _sent(upstream, BUILD_DOOR) == 1
    assert "PFactory did not give it" in _entry(cards, key)["detail"]


def test_a_card_planned_again_is_built_from_the_new_plan(client, cards, upstream):
    key = _build_failed(client, cards)
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "s-1", "status": "ingested"})
    act(client, key, "plan")
    _report(client, cards, key, "ev-plan", service="pfactory", task="s-1")

    act(client, key, "code")

    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (2, 0)


@pytest.mark.parametrize("code", [500, 401, 0])
def test_when_the_lookup_cannot_tell_nothing_is_sent(client, cards, upstream, code):
    key = _build_failed(client, cards)
    upstream.overrides[LOOKUP] = (code or 502, {"detail": "no"})

    for _ in range(card_intake._HISTORY_MAX + 2):  # the task id must survive
        act(client, key, "code")

    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (1, 0)
    assert _entry(cards, key)["status"] == "failed"
    assert "cannot tell" in _entry(cards, key)["detail"]
    upstream.overrides[LOOKUP] = (200, {"id": TASK})
    act(client, key, "code")
    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (1, 1)


def test_a_build_aifactory_says_is_running_is_followed(client, cards, upstream):
    key = _build_failed(client, cards)
    upstream.overrides[RECOVER] = (409, {"detail": "Task is still running"})
    upstream.overrides[RUNNING] = (200, {"is_running": True})

    act(client, key, "code")

    assert _entry(cards, key)["status"] == "dispatched"
    assert _sent(upstream, BUILD_DOOR) == 1
    # The failure that was already reported is not about the run being followed.
    _report(client, cards, key, "ev-other", "generating", "tfactory", "other")
    assert _entry(cards, key)["status"] == "dispatched"


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((409, {"detail": "Task waits for an approval"}), "waits for an approval"),
        ((200, {"success": True, "data": {"autoRestartError": "no slot"}}), "no slot"),
        ((200, {"success": True, "data": {"autoRestarted": False}}), "did not restart"),
    ],
)
def test_a_refused_recover_says_why_and_builds_nothing(client, cards, upstream, answer, said):
    key = _build_failed(client, cards)
    upstream.overrides[RECOVER] = answer
    upstream.overrides[RUNNING] = (200, {"is_running": False})

    act(client, key, "code")

    assert _entry(cards, key)["status"] == "failed"
    assert said in _entry(cards, key)["detail"]
    assert _sent(upstream, BUILD_DOOR) == 1


def test_a_queued_restart_counts_as_sent(client, cards, upstream):
    key = _build_failed(client, cards)
    upstream.overrides[RECOVER] = (200, {"success": True, "data": {"newStatus": "queued"}})

    act(client, key, "code")

    assert _entry(cards, key)["status"] == "dispatched"


def test_two_presses_from_one_read_recover_once(client, cards, upstream):
    key = _build_failed(client, cards)
    seen = cards.get(key)

    for _ in range(2):
        card_intake.dispatch_stage(cards, seen, Stage.CODE, transport=upstream.transport())

    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (1, 1)


def test_a_second_press_while_the_first_is_sending_is_refused(client, cards, upstream):
    key = _build_failed(client, cards)
    inner = upstream.transport()
    second: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == RECOVER and not second:
            second.append(
                card_intake.dispatch_stage(cards, cards.get(key), Stage.CODE, transport=inner)
            )
        response: httpx.Response = inner.handle_request(request)
        return response

    card_intake.dispatch_stage(
        cards, cards.get(key), Stage.CODE, transport=httpx.MockTransport(handler)
    )

    assert second[0]["dispatched"] is False
    assert _sent(upstream, RECOVER) == 1


@pytest.mark.parametrize(
    ("repository", "project", "agent", "resumed"),
    [
        (None, "proj-1", None, True),
        (7, "proj-1", None, False),  # the card moved to another repository
        (None, "proj-2", None, False),  # or to another AIFactory project
        (None, "proj-1", "codex", False),  # a person asked for another agent
    ],
)
def test_what_a_build_is_resumed_into(  # noqa: PLR0913 — fixtures and one case
    client, cards, repository, project, agent, resumed
):
    key = _build_failed(client, cards)
    card = cards.get(key)

    kept = card_intake._resumable(card, _entry(cards, key), repository, project, agent)

    assert (kept is not None) is resumed


# ── review round 1 ────────────────────────────────────────────────────────────


def test_a_lookup_that_says_it_failed_authorises_nothing(client, cards, upstream):
    key = _build_failed(client, cards)
    upstream.overrides[LOOKUP] = (200, {"success": False, "error": "unreadable"})

    act(client, key, "code")

    assert (_sent(upstream, BUILD_DOOR), _sent(upstream, RECOVER)) == (1, 0)


def test_a_newer_attempt_with_another_id_ends_the_older_one(client, cards):
    key = _build_failed(client, cards)
    old = _entry(cards, key)
    newer = {**old, "upstream_id": "no-project-id", "history": [old]}

    assert card_intake._resumable(cards.get(key), newer, None, "proj-1", None) is None


def test_run_on_a_never_planned_card_plans_when_the_task_is_gone(client, cards, upstream):
    key = _build_failed(client, cards)
    upstream.overrides[LOOKUP] = (404, {"detail": "Task not found"})
    upstream.overrides[PLAN_DOOR] = (200, {"session_id": "s-1", "status": "ingested"})

    act(client, key, "run")

    assert _sent(upstream, PLAN_DOOR) == 1
    assert _sent(upstream, BUILD_DOOR) == 1, "built before the plan"


@pytest.mark.parametrize(
    "answer",
    [
        {"success": False, "data": {"autoRestarted": True}},
        {"data": {"autoRestarted": True}},
        {"success": True, "data": {"autoRestarted": "no"}},
        {"success": True, "data": {"autoRestarted": True, "autoRestartError": "no slot"}},
    ],
)
def test_only_a_clear_restart_counts(client, cards, upstream, answer):
    key = _build_failed(client, cards)
    upstream.overrides[RECOVER] = (200, answer)

    act(client, key, "code")

    assert _entry(cards, key)["status"] == "failed"


def test_a_resumed_build_claims_only_later_reports(client, cards):
    key = _build_failed(client, cards)
    act(client, key, "code")

    [newest] = [r for r in card_scope._runs(cards.get(key)) if not r.past]

    assert newest.since is not None


def test_a_resume_for_the_same_agent_keeps_it(client, cards, upstream):
    upstream.overrides[BUILD_DOOR] = (200, {"task_id": TASK, "agent": "codex"})
    key = str(_card(client)["card_key"])
    card_intake.dispatch_stage(
        cards, cards.get(key), Stage.CODE, agent="codex", transport=upstream.transport()
    )
    _report(client, cards, key, "ev-fail", "failed")

    result = card_intake.dispatch_stage(
        cards, cards.get(key), Stage.CODE, agent="codex", transport=upstream.transport()
    )

    entry = _entry(cards, key)
    assert (entry["agent_used"], result["agent_used"], entry["detail"]) == (
        "codex",
        "codex",
        "resumed the earlier build",
    )
    assert _sent(upstream, BUILD_DOOR) == 1


# ── a build whose push failed (AIFactory#2666, spec section 6) ────────────────


@pytest.mark.parametrize("reason", ["branch_push_failed", "qa_rejected"])
def test_the_list_says_the_build_failed(reason):
    adapter = AIFactoryAdapter("http://upstream.invalid")

    item = adapter._normalize({"id": TASK, "status": "human_review", "reviewReason": reason})

    assert item is not None and item.result == "failed"


def test_the_card_says_why_the_build_failed(client, cards):
    key = str(_card(client)["card_key"])
    act(client, key, "code")

    _report(client, cards, key, "ev-fail", "failed", halt_reason="branch_push_failed")

    assert _entry(cards, key)["detail"] == "failed: branch_push_failed"


@pytest.mark.parametrize(
    ("task", "at", "status"),
    [
        (TASK, "2030-01-02T00:00:00+00:00", "done"),  # delivered by hand, later
        (TASK, "2020-01-01T00:00:00+00:00", "failed"),  # an older report
        ("proj-1:002-other", "2030-01-02T00:00:00+00:00", "failed"),
    ],
)
def test_a_later_completion_of_the_same_run_finishes_a_failed_build(
    client, cards, task, at, status
):
    key = str(_card(client)["card_key"])
    act(client, key, "code")
    _report(client, cards, key, "ev-fail", "failed", time="2030-01-01T00:00:00+00:00")

    _report(client, cards, key, "ev-done", task=task, time=at)

    assert _entry(cards, key)["status"] == status
    assert (cards.get(key).status == "blocked") is (status == "failed")


# ── review round 2 ────────────────────────────────────────────────────────────


def _failed_at(client, cards, at: str) -> str:
    key = str(_card(client)["card_key"])
    act(client, key, "code")
    _report(client, cards, key, "ev-fail", "failed", time=at)
    return key


def test_a_relayed_report_without_a_time_stays_untimed():
    body = {"correlation_key": "k", "task_id": TASK, "status": "completed"}

    event = parse_upstream_message(Service.AIFACTORY, json.dumps(body))

    assert event is not None and event.untimed


def test_a_completion_between_two_failures_does_not_win(client, cards):
    key = _failed_at(client, cards, "2030-01-01T00:00:00+00:00")
    _report(client, cards, key, "ev-fail-2", "failed", time="2030-01-03T00:00:00+00:00")

    _report(client, cards, key, "ev-done", time="2030-01-02T00:00:00+00:00")

    assert (_entry(cards, key)["status"], cards.get(key).status) == ("failed", "blocked")


def test_a_resumed_build_finishes_on_a_report_naming_its_project(client, cards):
    key = _build_failed(client, cards)
    act(client, key, "code")

    _report(client, cards, key, "ev-ok", project_id="proj-1")

    assert _entry(cards, key)["status"] == "done"

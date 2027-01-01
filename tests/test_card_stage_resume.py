"""#778: Run on a failed card resumes the build instead of paying for a new one."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from cards_harness import CONTRACT, Upstream
from cfactory import card_intake, card_ops
from cfactory.adapters.aifactory import AIFactoryAdapter
from cfactory.models import Stage
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    complete,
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
) -> None:
    """A completion event on the card's own key."""
    join = cards.get(key).correlation_key
    complete(client, service, event_id, status=status, task_id=task, key=join)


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

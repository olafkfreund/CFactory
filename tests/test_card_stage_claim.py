"""The first send of a stage is claimed before the upstream call (CFactory#713)."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

import httpx
import pytest
from cards_harness import Upstream
from cfactory import card_intake, issue_import
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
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

PLAN = "/api/plan/sessions/ingest-text"


class Died(BaseException):
    """The process going away between the claim and the answer."""


def during_send(upstream: Upstream, monkeypatch, then) -> None:
    """Run ``then`` once, while the first upstream POST is still unanswered."""
    plain = upstream.transport().handler
    pending = [then]

    def handler(request: httpx.Request) -> httpx.Response:
        if pending:
            upstream.calls.append((request.url.path, {}))
            pending.pop()()
            upstream.calls.pop()
        return plain(request)

    monkeypatch.setattr(upstream, "transport", lambda: httpx.MockTransport(handler))


@pytest.fixture
def client_with_hook(monkeypatch, request):
    """The REST client, with ``hook(then)`` to act during the next upstream send."""
    up = request.getfixturevalue("upstream")
    slot: list = []
    plain = up.transport().handler

    def handler(req: httpx.Request) -> httpx.Response:
        if slot:
            slot.pop()()
        return plain(req)

    monkeypatch.setattr(up, "transport", lambda: httpx.MockTransport(handler))
    return request.getfixturevalue("client"), slot.append, up


def _ready(client, action: str) -> str:
    key = _card(client)["card_key"]
    if action == "test":
        assert act(client, key, "code").status_code == 200
        complete(client, "aifactory", "code-done")
    return key


@pytest.mark.parametrize("action", ["plan", "code", "test", "run"])
def test_a_second_press_during_the_first_send_sends_nothing(client_with_hook, action):
    client, hook, upstream = client_with_hook
    key = _ready(client, action)
    before = len(upstream.calls)
    seen: dict = {}

    def second_operator() -> None:
        seen["rest"] = act(client, key, action)
        seen["mcp"] = act_mcp(client, key, action)

    hook(second_operator)
    assert act(client, key, action).status_code == 200

    assert len(upstream.calls) == before + 1
    assert seen["rest"].status_code == 409, seen["rest"].text
    assert "being sent" in seen["rest"].text
    assert "being sent" in str(seen["mcp"])


@pytest.mark.parametrize("when", ["during", "after"])
def test_a_caller_that_read_the_card_before_the_claim_sends_nothing(client_with_hook, cards, when):
    """Another replica: its card was read before the first press was recorded."""
    client, hook, upstream = client_with_hook
    key = _card(client)["card_key"]
    stale = cards.get(key)
    seen: dict = {}

    def other_replica() -> None:
        seen["result"] = card_intake.dispatch_stage(
            cards, stale, card_intake.Stage.PLAN, transport=upstream.transport()
        )

    if when == "during":
        hook(other_replica)
    assert act(client, key, "plan").status_code == 200
    if when == "after":
        other_replica()

    assert upstream.paths == [PLAN]
    assert seen["result"]["ok"] is False
    assert cards.get(key).stage_runs["plan"]["status"] == "dispatched"


def _die() -> None:
    raise Died


def _age_claim(cards, key: str, stage: str) -> None:
    def mutate(runs):
        runs[stage]["claimed_at"] = "2026-01-01T00:00:00+00:00"
        return runs, {}

    cards.update_stage_runs(key, mutate)


def _lose(client, cards, key: str, stage: str) -> dict:
    """Press ``stage`` and die before the answer; return the claim it left."""
    with pytest.raises(BaseException):  # noqa: B017 — anyio may wrap it
        act(client, key, stage)
    left = cards.get(key).stage_runs.get(stage, {})
    assert (left.get("status"), left.get("pressed")) == ("queued", True), left
    return left


def _set_runs(cards, key: str, **entries) -> None:
    def mutate(runs):
        runs.update(entries)
        return runs, {"status": "blocked"}

    cards.update_stage_runs(key, mutate)


def test_a_claim_left_by_a_dead_process_lapses(client_with_hook, cards):
    client, hook, _ = client_with_hook
    key = _card(client)["card_key"]
    hook(_die)
    left = _lose(client, cards, key, "plan")

    assert act(client, key, "plan").status_code == 409
    _age_claim(cards, key, "plan")
    assert act(client, key, "plan").status_code == 200

    now = cards.get(key).stage_runs["plan"]
    assert (now["status"], now["run_id"]) == ("dispatched", left["run_id"])


def test_an_event_does_not_send_a_press_that_got_no_answer(client_with_hook, cards):
    client, hook, upstream = client_with_hook
    key = _card(client)["card_key"]
    assert act(client, key, "plan").status_code == 200
    complete(client, "pfactory", "plan-done")
    hook(_die)
    _lose(client, cards, key, "code")
    _age_claim(cards, key, "code")
    sent = len(upstream.calls)

    complete(client, "pfactory", "plan-done-again")

    assert len(upstream.calls) == sent
    assert cards.get(key).stage_runs["code"]["status"] == "queued"


def test_a_press_that_got_no_answer_does_not_hold_back_the_verdict(client_with_hook, cards):
    client, hook, _ = client_with_hook
    key = _ready(client, "test")
    hook(_die)
    _lose(client, cards, key, "test")
    _age_claim(cards, key, "test")

    complete(client, "tfactory", "test-done")

    assert cards.get(key).status == "done"
    assert cards.get(key).stage_runs["test"]["status"] == "queued"


def test_a_press_with_no_answer_leaves_the_earlier_attempt_standing():
    older = {"status": "failed", "run_id": "0", "dispatched_at": "2026-01-01T00:00:00+00:00"}
    earlier = {"status": "failed", "run_id": "a"}
    lost = {"status": "queued", "pressed": True, "run_id": "b", "history": [earlier, older]}
    first = {"status": "queued", "pressed": True, "run_id": "c"}
    waiting = {"status": "queued", "run_id": "d"}

    read = card_intake._answered({"code": lost, "test": first, "plan": waiting})

    # The older attempts stay: _reported_unsent reads them for an earlier dispatch.
    assert read == {"code": {**earlier, "history": [older]}, "test": {}, "plan": waiting}


def test_a_stop_on_a_press_with_no_answer_says_it_may_be_running(client_with_hook, cards):
    client, hook, _ = client_with_hook
    key = _card(client)["card_key"]
    hook(_die)
    _lose(client, cards, key, "plan")
    _age_claim(cards, key, "plan")
    entry = cards.get(key).stage_runs["plan"]

    _, fields = card_intake._reserve_stop(entry, entry["run_id"], 0, entry.get("repository_id"))

    assert "got no answer" in fields["detail"]


def test_a_stalled_claim_on_a_first_send_sends_nothing(client, cards, upstream, monkeypatch):
    real = card_intake._claim

    def stalled(*args, **kwargs):
        claimed = real(*args, **kwargs)
        assert not isinstance(claimed, dict)
        _age_claim(args[0], claimed.card_key, "plan")
        return args[0].get(claimed.card_key)

    monkeypatch.setattr(card_intake, "_claim", stalled)
    key = _card(client)["card_key"]

    act(client, key, "plan")

    assert upstream.calls == []
    assert cards.get(key).stage_runs["plan"]["status"] == "queued"


def test_a_lost_press_does_not_hide_a_stop_from_another_stage_s_verdict(client_with_hook, cards):
    client, hook, _ = client_with_hook
    key = _card(client)["card_key"]
    assert act(client, key, "plan").status_code == 200
    stopped = {**cards.get(key).stage_runs["plan"], "status": "stopped"}
    _set_runs(cards, key, plan=stopped)
    hook(_die)
    _lose(client, cards, key, "plan")
    _age_claim(cards, key, "plan")

    assert act(client, key, "code").status_code == 200
    assert cards.get(key).status == "blocked"
    complete(client, "aifactory", "code-done")

    assert cards.get(key).stage_runs["code"]["status"] == "done"
    assert cards.get(key).status == "blocked"


def test_a_lost_press_does_not_hide_a_stop_from_the_sequence(client_with_hook, cards):
    client, _, upstream = client_with_hook
    key = _card(client)["card_key"]
    assert act(client, key, "plan").status_code == 200
    plan = {"status": "queued", "run_id": "p", "service": "pfactory"}
    stopped = {"status": "stopped", "run_id": "a", "service": "aifactory"}
    lost = {**stopped, "status": "queued", "run_id": "b", "pressed": True, "history": [stopped]}
    _set_runs(cards, key, plan=plan, code=lost)
    sent = len(upstream.calls)

    complete(client, "pfactory", "plan-done")

    assert len(upstream.calls) == sent


def test_a_lost_first_press_does_not_stop_the_issue_from_moving_the_card(client_with_hook, cards):
    client, hook, _ = client_with_hook
    key = _card(client)["card_key"]
    hook(_die)
    _lose(client, cards, key, "plan")

    assert not issue_import._entered_the_factory(cards.get(key))


def test_a_lost_press_does_not_change_what_a_settled_stage_makes_the_card():
    done = {"status": "done", "run_id": "a", "dispatched_at": "2026-01-01T00:00:00+00:00"}
    lost = {"status": "queued", "pressed": True, "run_id": "b"}
    over_stop = {**lost, "history": [{"status": "stopped", "run_id": "c"}]}

    # After a stop leaves as done, and after a poll: nothing is still owed.
    assert card_intake._fields_after_stop({"code": done, "test": lost}, "done") == {
        "status": "done"
    }
    assert card_intake._polled_status({"plan": done, "code": over_stop}) == {}


def test_a_lost_earlier_press_does_not_hold_back_the_sequence(client_with_hook, cards):
    client, _, upstream = client_with_hook
    key = _card(client)["card_key"]
    assert act(client, key, "plan").status_code == 200
    lost = {"status": "queued", "pressed": True, "run_id": "p", "service": "pfactory"}
    _set_runs(cards, key, plan=lost, code={"status": "queued", "run_id": "c"})
    sent = len(upstream.calls)

    complete(client, "pfactory", "plan-done")

    assert len(upstream.calls) == sent + 1
    assert cards.get(key).stage_runs["code"]["status"] == "dispatched"

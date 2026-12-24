"""The code stage can name its coding agent (#676), passed through to AIFactory."""

# ruff: noqa: F811 — the imported fixtures are the test arguments
from __future__ import annotations

import json

import pytest
from test_card_stage_actions import (  # noqa: F401 — the fixtures come with the harness
    CODE_DOOR,
    MCP_AUTH,
    PLAN_DOOR,
    _card,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    complete,
    items,
    upstream,
)


def answers(upstream, **body):
    """What AIFactory's from-issue answers."""
    upstream.overrides[CODE_DOOR] = (200, {"task_id": "proj-1:003-x", **body})


def code(client, key, **body):
    return client.post(f"/api/cards/{key}/actions/code", json=body)


def mcp_code(client, key, tool="cfactory_code_card", **args):
    resp = client.post(
        "/mcp",
        headers=MCP_AUTH,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": {"card_key": key, **args}},
        },
    )
    return json.loads(resp.json()["result"]["content"][0]["text"])


def test_agent_reaches_aifactory_and_shows_on_the_card(client, upstream, audit):
    answers(upstream, agent="codex")
    card = _card(client)

    body = code(client, card["card_key"], agent="codex").json()

    assert upstream.payload_for(CODE_DOOR)["agent"] == "codex"
    assert body["card"]["stage_runs"]["code"]["agent"] == "codex"
    assert body["dispatch_receipt"][0]["agent"] == "codex"
    assert body["stage"]["warnings"] == []
    assert any(e.endpoint.endswith("?agent=codex") for e in audit.list())


def test_mcp_passes_the_agent_too(client, upstream):
    answers(upstream, agent="antigravity")
    card = _card(client)

    body = mcp_code(client, card["card_key"], agent="antigravity")

    assert upstream.payload_for(CODE_DOOR)["agent"] == "antigravity"
    assert body["dispatch_receipt"][0]["agent"] == "antigravity"


@pytest.mark.parametrize("bad", ["gpt", "", 1])
def test_an_unknown_agent_sends_nothing(client, upstream, bad):
    card = _card(client)

    resp = code(client, card["card_key"], agent=bad)
    ran = client.post(f"/api/cards/{card['card_key']}/actions/run", json={"agent": bad})

    assert resp.status_code == 422
    assert resp.json()["detail"]["reason"] == "invalid_agent"
    assert ran.status_code == 422
    assert ran.json()["detail"]["reason"] == "invalid_agent"
    for tool in ("cfactory_code_card", "cfactory_run_card"):
        said = mcp_code(client, card["card_key"], tool=tool, agent=bad)
        assert said["reason"] == "invalid_agent"
    assert upstream.paths == []


def test_without_an_agent_nothing_changes(client, upstream):
    card = _card(client)

    body = act(client, card["card_key"], "code").json()

    assert "agent" not in upstream.payload_for(CODE_DOOR)
    assert "agent" not in body["card"]["stage_runs"]["code"]
    assert "agent" not in body["dispatch_receipt"][0]


def test_run_keeps_the_agent_for_the_later_code_stage(client, upstream, cards):
    answers(upstream, agent="codex")
    card = _card(client)

    client.post(f"/api/cards/{card['card_key']}/actions/run", json={"agent": "codex"})
    assert upstream.paths == [PLAN_DOOR]
    assert "agent" not in upstream.payload_for(PLAN_DOOR)
    assert cards.get(card["card_key"]).stage_runs["code"]["agent"] == "codex"
    complete(client, "pfactory", "ev-plan", key=cards.get(card["card_key"]).correlation_key)

    assert upstream.payload_for(CODE_DOOR)["agent"] == "codex"


@pytest.mark.parametrize("used", [None, "claude"])
def test_an_agent_not_honoured_is_said_and_nothing_is_resent(client, upstream, used):
    answers(upstream, **({"agent": used} if used else {}))
    card = _card(client)

    body = code(client, card["card_key"], agent="codex").json()

    assert upstream.paths == [CODE_DOOR]
    assert "not honoured" in body["stage"]["warnings"][0]
    entry = body["card"]["stage_runs"]["code"]
    assert entry["status"] == "dispatched"
    assert entry["agent_used"] == used
    assert "not honoured" in entry["detail"]


def test_agent_unavailable_reaches_the_caller_and_nothing_is_dispatched(client, upstream):
    message = "Agent 'codex' is not enabled on this deployment (AIFACTORY_RUNTIMES)."
    upstream.overrides[CODE_DOOR] = (
        422,
        {"detail": {"error": "agent_unavailable", "message": message}},
    )
    card = _card(client)

    body = code(client, card["card_key"], agent="codex").json()

    assert upstream.paths == [CODE_DOOR]
    assert body["stage"]["dispatched"] is False
    assert message in body["stage"]["reason"]
    assert body["card"]["stage_runs"]["code"]["status"] == "failed"
    assert message in body["card"]["stage_runs"]["code"]["detail"]


def run(client, key, **body):
    return client.post(f"/api/cards/{key}/actions/run", json=body)


def plan_fails(upstream, client, cards):
    """A run by MCP whose plan stage fails, leaving the code stage queued."""
    upstream.overrides[PLAN_DOOR] = (500, {})
    card = _card(client)
    mcp_code(client, card["card_key"], tool="cfactory_run_card", agent="codex")
    assert cards.get(card["card_key"]).stage_runs["code"]["agent"] == "codex"
    del upstream.overrides[PLAN_DOOR]
    return card


def test_a_resumed_run_keeps_the_queued_agent(client, upstream, cards):
    answers(upstream, agent="codex")
    card = plan_fails(upstream, client, cards)

    run(client, card["card_key"])

    assert cards.get(card["card_key"]).stage_runs["code"]["agent"] == "codex"
    complete(client, "pfactory", "ev-plan", key=cards.get(card["card_key"]).correlation_key)
    assert upstream.payload_for(CODE_DOOR)["agent"] == "codex"


@pytest.mark.parametrize(("given", "sent"), [({}, "codex"), ({"agent": "claude"}, "claude")])
def test_a_queued_code_stage_sends_the_stored_or_the_given_agent(
    client, upstream, cards, given, sent
):
    answers(upstream, agent=sent)
    card = plan_fails(upstream, client, cards)

    code(client, card["card_key"], **given)

    assert upstream.payload_for(CODE_DOOR)["agent"] == sent


def test_run_says_when_the_code_stage_is_already_done(client, upstream, cards):
    card = _card(client)
    act(client, card["card_key"], "code")
    complete(client, "aifactory", "ev-code", key=cards.get(card["card_key"]).correlation_key)

    body = run(client, card["card_key"], agent="codex").json()

    assert any("agent codex ignored" in w for w in body["stage"]["warnings"])
    assert "agent" not in upstream.payload_for(CODE_DOOR)


def test_a_long_upstream_message_is_cut(client, upstream):
    upstream.overrides[CODE_DOOR] = (422, {"detail": {"message": "x" * 2000}})
    card = _card(client)

    body = code(client, card["card_key"], agent="codex").json()

    detail = body["card"]["stage_runs"]["code"]["detail"]
    assert "x" * 100 in detail
    assert len(detail) < 600


@pytest.mark.parametrize("detail", [{}, {"message": ""}, {"error": None}])
def test_a_refusal_without_a_text_adds_nothing(client, upstream, detail):
    upstream.overrides[CODE_DOOR] = (422, {"detail": detail})

    stage = code(client, _card(client)["card_key"], agent="codex").json()["stage"]

    assert stage["reason"] == "dispatch failed: HTTP 422"


@pytest.mark.parametrize(
    ("answer", "stored"), [("x" * 5000, "x" * 64), ({"a": 1}, None), (7, None)]
)
def test_an_odd_agent_in_the_answer_is_not_stored_as_it_is(client, upstream, answer, stored):
    answers(upstream, agent=answer)

    body = code(client, _card(client)["card_key"], agent="codex").json()

    entry = body["card"]["stage_runs"]["code"]
    assert entry["agent_used"] == body["stage"]["agent_used"] == stored
    assert "not honoured" in entry["detail"]
    assert len(entry["detail"]) < 200

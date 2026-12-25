"""Dispatch receipts describe the stage attempts written by this call."""

import pytest
import test_card_stage_actions as stage_actions
from cards_harness import Upstream
from cfactory import card_intake
from cfactory.access import CardAccess, card_access_dep
from cfactory.cards import CardCreate, CardStore
from cfactory.config import Settings
from cfactory.models import Stage
from test_mcp_board_tools import payload

audit = stage_actions.audit
client = stage_actions.client
items = stage_actions.items


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        intake_project_id="proj-1",
        upstream_token=None,
        aifactory_token=None,
        pfactory_token=None,
        tfactory_token=None,
        github_token=None,
        git_provider_token=None,
    )


def test_same_queued_attempt_only_returns_a_receipt_to_the_writer(cards, settings, upstream):
    card = cards.create(CardCreate(title="Queued code", tier="low"))
    queued = card_intake._write_runs(
        cards, card, {"code": {"run_id": "queued-code", "status": "queued", "repository_id": None}}
    )

    first = card_intake.dispatch_stage(
        cards, queued, Stage.CODE, settings=settings, transport=upstream.transport()
    )
    second = card_intake.dispatch_stage(
        cards, queued, Stage.CODE, settings=settings, transport=upstream.transport()
    )

    assert second["dispatched"] is False
    assert second["ok"] is False
    assert second["reason"] == "superseded: the stage changed while it was being dispatched"
    assert "receipt" not in second
    assert first["dispatched"] is True
    assert first["receipt"] == [
        {
            "stage": "code",
            "run_id": "queued-code",
            "revision": 2,
            "repository_id": None,
            "status": "dispatched",
        }
    ]
    assert upstream.paths == [card_intake.AIFACTORY_INTAKE_ENDPOINT]  # sent once (#673)


@pytest.mark.parametrize("all_or_nothing", [False, True])
def test_write_runs_applied_names_only_include_committed_stages(cards, all_or_nothing):
    snapshot = cards.create(CardCreate(title="Mixed updates"))
    current = card_intake._write_runs(
        cards, snapshot, {"plan": {"run_id": "current-plan", "status": "queued"}}
    )
    applied_names = ["previous-call"]

    written = card_intake._write_runs(
        cards,
        snapshot,
        {
            "code": {"run_id": "new-code", "status": "queued"},
            "plan": {"run_id": "stale-plan", "status": "queued"},
        },
        all_or_nothing=all_or_nothing,
        applied_names=applied_names,
    )

    assert applied_names == ([] if all_or_nothing else ["code"])
    assert cards.get(snapshot.card_key).stage_runs == written.stage_runs
    assert written.stage_runs["plan"] == current.stage_runs["plan"]
    assert ("code" in written.stage_runs) is not all_or_nothing


@pytest.mark.parametrize("plan_http_status", [200, 500])
def test_sequence_returns_later_queued_stages_even_if_plan_fails(
    cards, settings, upstream, plan_http_status
):
    card = cards.create(CardCreate(title="Run the pipeline", tier="hard"))
    if plan_http_status == 500:
        upstream.fail_at(card_intake.PFACTORY_INTAKE_ENDPOINT)

    result = card_intake.start_sequence(
        cards, card, settings=settings, transport=upstream.transport()
    )

    assert result["sequence"] == ["plan", "code", "test"]
    assert result["status_code"] == plan_http_status
    assert result["dispatched"] is (plan_http_status == 200)
    assert upstream.paths == [card_intake.PFACTORY_INTAKE_ENDPOINT]
    runs = cards.get(card.card_key).stage_runs
    expected = [("code", 1, "queued"), ("test", 1, "queued")]
    if plan_http_status == 200:
        expected.insert(0, ("plan", 2, "dispatched"))
    assert result["receipt"] == [
        {
            "stage": stage,
            "run_id": runs[stage]["run_id"],
            "revision": revision,
            "repository_id": None,
            "status": status,
        }
        for stage, revision, status in expected
    ]


def test_sequence_refused_after_queue_write_returns_all_queued_stages(cards, settings, upstream):
    card = cards.create(CardCreate(title="Missing intake project", tier="hard"))
    card = card_intake._write_runs(
        cards, card, {"plan": {"run_id": "completed-plan", "status": "done"}}
    )
    settings.intake_project_id = None

    result = card_intake.start_sequence(
        cards, card, settings=settings, transport=upstream.transport()
    )

    assert result["refused"] == "no_intake_project"
    assert result["sequence"] == ["code", "test"]
    assert upstream.paths == []
    runs = cards.get(card.card_key).stage_runs
    assert result["receipt"] == [
        {
            "stage": stage,
            "run_id": runs[stage]["run_id"],
            "revision": 1,
            "repository_id": None,
            "status": "queued",
        }
        for stage in ("code", "test")
    ]


def test_no_ops_do_not_return_existing_attempts(cards, settings, upstream):
    card = cards.create(CardCreate(title="Completed pipeline", tier="hard"))
    card = card_intake._write_runs(
        cards,
        card,
        {
            stage.value: {"run_id": f"finished-{stage.value}", "status": "done"}
            for stage in card_intake.SEQUENCE
        },
    )
    options = {"settings": settings, "transport": upstream.transport()}

    implicit = card_intake.dispatch_card(cards, card, **options)
    explicit = card_intake.dispatch_stage(cards, card, Stage.PLAN, **options)
    sequence = card_intake.start_sequence(cards, card, **options)

    assert implicit["reason"] == "already dispatched"
    assert explicit["skipped"] == "stage_already_complete"
    assert sequence["skipped"] == "sequence_already_complete"
    assert all("receipt" not in result for result in (implicit, explicit, sequence))
    assert upstream.paths == []


def _stage_reply(client, card_key, action, surface, status=200):
    if surface == "mcp":
        return stage_actions.act_mcp(client, card_key, action)
    response = stage_actions.act(client, card_key, action)
    assert response.status_code == status, response.text
    body = response.json()
    return body if status == 200 else body["detail"]


def _expected_receipt(runs, *stages):
    return [
        {
            "stage": stage,
            **{key: runs[stage][key] for key in ("run_id", "revision", "repository_id", "status")},
        }
        for stage in stages
    ]


@pytest.mark.parametrize("surface", ["mcp", "rest"])
@pytest.mark.parametrize("action", ["plan", "code", "test", "run"])
def test_stage_reply_has_a_top_level_receipt(client, cards, action, surface):
    card = cards.create(CardCreate(title="Stage reply", tier="hard", correlation_key="build"))
    if action == "test":
        card_intake._write_runs(cards, card, {"code": {"status": "done"}})

    reply = _stage_reply(client, card.card_key, action, surface)

    stages = ("plan", "code", "test") if action == "run" else (action,)
    assert reply["stage"]["dispatched"] is True
    assert "receipt" not in reply["stage"]
    assert reply["dispatch_receipt"] == _expected_receipt(reply["card"]["stage_runs"], *stages)
    assert reply["dispatch_receipt"][0]["status"] == "dispatched"
    assert all(item["status"] == "queued" for item in reply["dispatch_receipt"][1:])


@pytest.mark.parametrize("surface", ["mcp", "rest"])
def test_stage_reply_has_a_null_receipt_for_a_no_op(client, cards, surface):
    card = cards.create(CardCreate(title="Completed plan", tier="hard"))
    card_intake._write_runs(cards, card, {"plan": {"run_id": "done-plan", "status": "done"}})

    reply = _stage_reply(client, card.card_key, "plan", surface)

    assert reply["stage"]["skipped"] == "stage_already_complete"
    assert reply["dispatch_receipt"] is None


@pytest.mark.parametrize("surface", ["mcp", "rest"])
def test_replaced_before_reply_keeps_the_attempt_written_by_this_call(
    client, cards, surface, monkeypatch
):
    card = cards.create(CardCreate(title="Replaced attempt", tier="hard"))
    original_get = cards.get
    first_attempt = {}

    def replacing_get(key):
        current = original_get(key)
        if key == card.card_key and current.stage_runs and not first_attempt:
            first_attempt.update(current.stage_runs)
            return card_intake._write_runs(
                cards, current, {"code": {"run_id": "later-code", "status": "queued"}}
            )
        return current

    monkeypatch.setattr(cards, "get", replacing_get)
    reply = _stage_reply(client, card.card_key, "code", surface)

    assert reply["dispatch_receipt"] == _expected_receipt(first_attempt, "code")
    assert reply["card"]["stage_runs"]["code"]["run_id"] == "later-code"


@pytest.mark.parametrize("action", ["create", "update", "move"])
@pytest.mark.parametrize("status", ["ready", "backlog"])
def test_card_write_receipt_is_only_on_mcp_write_replies(client, cards, action, status):
    args = {"status": status}
    if action == "create":
        args.update(title="MCP write", tier="low")
    else:
        card = cards.create(CardCreate(title="MCP write", tier="low"))
        args["card_key"] = card.card_key
        if action == "update":
            args["title"] = "Updated title"

    reply = payload(client, "stage-secret", f"cfactory_{action}_card", args)

    key = reply["card_key"]
    stored = cards.get(key)
    assert reply["dispatch_receipt"] == (
        _expected_receipt(stored.stage_runs, "code") if status == "ready" else None
    )
    assert stored.dispatch_receipt is None
    assert "dispatch_receipt" not in stored.model_dump()
    assert "dispatch_receipt" not in client.get(f"/api/cards/{key}").json()
    assert "dispatch_receipt" not in stage_actions.call_mcp(
        client, "cfactory_get_card", {"card_key": key}
    )


@pytest.mark.parametrize("action", ["code", "run"])
def test_round_trip_stops_only_the_attempt_named_in_the_receipt(client, cards, upstream, action):
    card = cards.create(CardCreate(title="Stop this attempt", tier="hard"))
    key = card.card_key
    reply = stage_actions.act_mcp(client, key, action)
    item = next(item for item in reply["dispatch_receipt"] if item["stage"] == "code")
    args = {
        "card_key": key,
        "stage": item["stage"],
        "run_id": item["run_id"],
        "repository_id": item["repository_id"],
        "expected_revision": item["revision"],
    }

    answer = stage_actions.call_mcp(client, "cfactory_stop_card_stage", args)

    assert answer["outcome"] in ({"stopped", "stop_accepted"} if action == "code" else {"stopped"})
    assert answer["run_id"] == item["run_id"]
    settled = cards.get(key)
    assert settled.stage_runs["code"]["status"] in {"stopping", "stopped"}
    for stage in reply["card"]["stage_runs"].keys() - {"code"}:
        assert settled.stage_runs[stage] == reply["card"]["stage_runs"][stage]

    stage_actions._relay_done(cards, key)
    later = card_intake._write_runs(
        cards, cards.get(key), {"code": {"run_id": "later-code", "status": "queued"}}
    )
    calls = list(upstream.paths)
    stage_actions.call_mcp(client, "cfactory_stop_card_stage", args)
    assert cards.get(key).stage_runs == later.stage_runs
    assert cards.get(key).stage_runs["code"]["run_id"] == "later-code"
    assert upstream.paths == calls


@pytest.mark.parametrize("surface", ["mcp", "rest"])
@pytest.mark.parametrize("queued", [True, False])
def test_run_refusal_exposes_a_receipt_only_when_it_queued_stages(  # noqa: PLR0913 — fixtures and cases
    client, cards, monkeypatch, settings, surface, queued, audit, upstream
):
    settings.intake_project_id = None
    monkeypatch.setattr(card_intake, "get_settings", lambda: settings)
    card = cards.create(CardCreate(title="Refused run", tier="hard" if queued else None))
    if queued:
        card_intake._write_runs(cards, card, {"plan": {"status": "done"}})

    reply = _stage_reply(client, card.card_key, "run", surface, status=409)

    reason = reply.pop("reason")
    detail = reply.pop("error" if surface == "mcp" else "message")
    assert reason == ("no_intake_project" if queued else "no_tier")
    assert detail
    expected = cards.get(card.card_key).stage_runs
    assert reply == (
        {"dispatch_receipt": _expected_receipt(expected, "code", "test")} if queued else {}
    )
    assert upstream.paths == []
    assert audit.list() == []


@pytest.mark.parametrize("change", ["reassignment", "deletion"])
@pytest.mark.parametrize("refused", [False, True])
def test_receipt_withheld_when_card_is_no_longer_visible(  # noqa: PLR0913 — fixtures and cases
    client, cards, change, refused, monkeypatch, settings
):
    monkeypatch.setattr(card_intake, "get_settings", lambda: settings)
    access = CardAccess(mode="grants", roles={"proj-1": "member"})
    client.app.dependency_overrides[card_access_dep] = lambda: access
    card = cards.create(CardCreate(title="Visibility changed", tier="hard"), project_id="proj-1")
    if refused:
        monkeypatch.setattr(
            card_intake,
            "refuse_reason",
            lambda *_args, **_kwargs: card_intake.StageRefusal(
                "test_refusal", "Refused after queueing"
            ),
        )
    original_get = cards.get
    queued_runs = {}

    def changing_get(key):
        current = original_get(key)
        if key == card.card_key and current.stage_runs and not queued_runs:
            queued_runs.update(current.stage_runs)
            if change == "deletion":
                changed = cards.delete(key)
            else:
                changed = cards.update(key, {"project_id": "other-project"})
            assert changed
        return original_get(key)

    monkeypatch.setattr(cards, "get", changing_get)
    response = stage_actions.act(client, card.card_key, "run")

    assert set(queued_runs) == {"plan", "code", "test"}
    for entry in queued_runs.values():
        assert entry["run_id"] not in response.text
    if change == "reassignment":
        assert response.status_code == 404
    elif refused:
        assert response.status_code == 409
        assert response.json()["detail"] == {
            "reason": "test_refusal",
            "message": "Refused after queueing",
        }
    else:
        assert response.status_code == 200
        assert response.json()["card"] is None
        assert response.json()["dispatch_receipt"] is None


@pytest.mark.parametrize(
    "tool_name",
    [
        "cfactory_create_card",
        "cfactory_update_card",
        "cfactory_move_card",
        "cfactory_plan_card",
        "cfactory_code_card",
        "cfactory_test_card",
        "cfactory_run_card",
    ],
)
def test_tool_descriptions_name_dispatch_receipt(tool_name):
    descriptions = {tool["name"]: tool["description"] for tool in stage_actions.mcp.BOARD_TOOLS}
    assert "dispatch_receipt" in descriptions[tool_name]

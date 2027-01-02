"""Explicit plan / code / test stage actions and run-the-sequence (RFC-0020 §3.7, #369).

Contract points covered:

* each stage action dispatches to the RIGHT service — plan to PFactory, code to
  AIFactory, test to TFactory — overriding tier routing for the destination while
  the tier still supplies the payload;
* an IMPOSSIBLE transition is refused with a machine-readable reason and a human
  sentence, never dispatched into nothing (this is mutation check (a));
* a sequence runs its stages IN ORDER, advancing on the same completion event that
  threads the work-item timeline, and stops on the first failure with the card
  blocked and the reason recorded;
* re-invoking is IDEMPOTENT: a completed stage is skipped, a live one refused, and
  a sequence never re-dispatches a stage that already ran (mutation check (b));
* a mid-sequence card never reads ``done`` — the honesty property, since a card
  that flashed done after planning and walked itself back would be lying;
* REST and MCP produce identical behaviour, which is a property of both going
  through ``card_ops`` rather than a coincidence between two implementations.
"""

from __future__ import annotations

import json
from functools import partial

import pytest
from cards_harness import Upstream, build_client
from cfactory import card_intake, config, mcp, upstream_ws
from cfactory.audit import AuditStore
from cfactory.auth import reset_keystore
from cfactory.cards import CardCreate, CardStore
from cfactory.config import Settings
from cfactory.models import Service
from cfactory.store import WorkItemStore
from cfactory.ws import ConnectionManager
from fastapi.testclient import TestClient

# Not a credential: the HMAC anchor for the temp audit chain in these tests.
_TEST_HMAC = "stage-actions-test-hmac"

PLAN_DOOR = card_intake.PFACTORY_INTAKE_ENDPOINT
CODE_DOOR = card_intake.AIFACTORY_INTAKE_ENDPOINT
TEST_DOOR = card_intake.TFACTORY_INTAKE_ENDPOINT

# The MCP twin of each REST action, so every behavioural assertion below can be
# re-run over the other transport without restating it.
MCP_TOOL = {
    "plan": "cfactory_plan_card",
    "code": "cfactory_code_card",
    "test": "cfactory_test_card",
    "run": "cfactory_run_card",
}
MCP_AUTH = {"Authorization": "Bearer stage-secret"}


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def items(tmp_path):
    return WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")


@pytest.fixture
def audit(tmp_path):
    return AuditStore(f"sqlite:///{tmp_path / 'cards.db'}", hmac_secret=_TEST_HMAC)


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture
def client(cards, items, audit, upstream, monkeypatch):
    """One TestClient serving BOTH surfaces over one set of stores and one mock
    upstream, so every behavioural claim can be re-asserted over MCP without a
    second harness that could drift from this one."""
    # An intake project is configured, so the code and test doors have a target.
    monkeypatch.setattr(card_intake, "get_settings", lambda: Settings(intake_project_id="proj-1"))
    # MCP resolves its own collaborators (no Depends), so patch the seams it calls.
    monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: cards)
    monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
    monkeypatch.setattr(mcp, "action_transport_dep", upstream.transport)
    # The legacy full-scope bearer, so the MCP twins are reachable in one line.
    monkeypatch.setenv("CFACTORY_MCP_SECRET", "stage-secret")
    config.reset_settings()
    return build_client(cards, items, audit, upstream)


@pytest.fixture(autouse=True)
def _restore_keystore():
    yield
    reset_keystore()


# ── helpers ───────────────────────────────────────────────────────────────────


def _card(client, **overrides) -> dict:
    body = {
        "title": "Ship the widget",
        "acceptance_criteria": ["AC#1: it ships"],
        "tier": "low",
    }
    body.update(overrides)
    resp = client.post("/api/cards", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def act(client, card_key: str, action: str):
    """Invoke one stage action over REST."""
    return client.post(f"/api/cards/{card_key}/actions/{action}")


def act_mcp(client, card_key: str, action: str) -> dict:
    """Invoke the same action over MCP, returning the tool's decoded payload."""
    resp = client.post(
        "/mcp",
        headers=MCP_AUTH,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": MCP_TOOL[action], "arguments": {"card_key": card_key}},
        },
    )
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def complete(  # noqa: PLR0913 — one per event field
    client,
    service: str,
    event_id: str,
    status: str = "completed",
    key: str = "task-7",
    task_id: str = "task-7",
):
    """Feed the completion event that settles a stage (and advances a sequence)."""
    resp = client.post(
        "/api/events",
        json={
            "id": event_id,
            "correlation_key": key,
            "service": service,
            "task_id": task_id,
            "status": status,
            # TFactory's result carries its verdict; without one a test waits (#779).
            **({"outcome": "success"} if (service, status) == ("tfactory", "completed") else {}),
        },
    )
    assert resp.status_code == 200, resp.text
    return resp


# ── each stage goes to the right service ──────────────────────────────────────


@pytest.mark.parametrize(
    ("action", "door", "service"),
    [("plan", PLAN_DOOR, "pfactory"), ("code", CODE_DOOR, "aifactory")],
)
def test_stage_action_dispatches_to_its_own_service(client, upstream, action, door, service):
    """plan -> PFactory, code -> AIFactory, whatever the tier says."""
    card = _card(client)

    resp = act(client, card["card_key"], action)

    assert resp.status_code == 200, resp.text
    assert upstream.paths == [door]
    body = resp.json()
    assert body["stage"]["target_service"] == service
    assert body["stage"]["dispatched"] is True
    assert body["card"]["stage_runs"][action]["status"] == "dispatched"


def test_test_stage_dispatches_to_tfactory_once_a_build_exists(client, upstream):
    """The third door, reached only after a build completed."""
    card = _card(client)
    act(client, card["card_key"], "code")
    complete(client, "aifactory", "ev-code")

    resp = act(client, card["card_key"], "test")

    assert resp.status_code == 200, resp.text
    assert upstream.paths == [CODE_DOOR, TEST_DOOR]
    assert resp.json()["stage"]["target_service"] == "tfactory"
    # TFactory's spec-ingest door keys the verification workspace on spec_id and
    # generates lanes from the spec text, so the card's own key + brief go through.
    payload = upstream.payload_for(TEST_DOOR)
    assert payload["project_id"] == "proj-1"
    assert payload["spec_id"] == card["card_key"]
    assert "AC#1: it ships" in payload["spec_text"]


@pytest.mark.parametrize(
    ("correlation_key", "event_key"), [(None, "af-proj-1:003-x"), ("o/r#42", "o/r#42")]
)
def test_code_stage_settles_on_aifactory_shaped_completion(
    client, upstream, cards, correlation_key, event_key
):
    """#478: from-issue answers with ``<project>:<spec>``, but AIFactory keys its
    completion event on its ``correlation_key`` or ``af-<spec>``. The card must be
    joined on the key the event will carry, or the CODE stage never settles."""
    upstream.overrides[CODE_DOOR] = (
        200,
        {"task_id": "proj-1:003-x", "spec_id": "003-x", "correlation_key": correlation_key},
    )
    card = _card(client)
    act(client, card["card_key"], "code")

    complete(client, "aifactory", "ev-af", key=event_key, task_id="proj-1:003-x")

    settled = cards.get(card["card_key"])
    assert settled.correlation_key == event_key
    assert settled.stage_runs["code"]["status"] == "done"


def test_explicit_plan_overrides_tier_routing_and_says_so(client, upstream):
    """A `low` card would skip planning; asking for it plans anyway, with a warning
    naming the override rather than a silent surprise."""
    card = _card(client, tier="low")

    resp = act(client, card["card_key"], "plan")

    assert upstream.paths == [PLAN_DOOR]
    assert any(w.startswith("tier_override") for w in resp.json()["stage"]["warnings"])


def test_coding_a_hard_card_with_no_plan_warns_that_a_stage_was_skipped(client, upstream):
    """Allowed, not refused — building without a plan is a lossy choice a human is
    entitled to make, so it is surfaced instead of blocked."""
    card = _card(client, tier="hard")

    resp = act(client, card["card_key"], "code")

    assert resp.status_code == 200
    assert upstream.paths == [CODE_DOOR]
    assert any(w.startswith("plan_skipped") for w in resp.json()["stage"]["warnings"])


# ── impossible transitions are refused, never dispatched ──────────────────────


def test_testing_a_card_that_was_never_built_is_refused(client, upstream):
    """MUTATION CHECK (a): break the precondition and this test catches TFactory
    being asked to verify a build that does not exist."""
    card = _card(client)

    resp = act(client, card["card_key"], "test")

    assert resp.status_code == 409, resp.text
    assert resp.json()["detail"]["reason"] == "no_build_to_verify"
    assert (
        "never built" in resp.json()["detail"]["message"]
        or "completed build" in (resp.json()["detail"]["message"])
    )
    assert upstream.calls == [], "a refused transition must not reach any upstream"


def test_testing_a_card_whose_build_is_still_running_is_refused(client, upstream):
    """A dispatched-but-unfinished build is not a build to verify."""
    card = _card(client)
    act(client, card["card_key"], "code")

    resp = act(client, card["card_key"], "test")

    assert resp.status_code == 409
    assert resp.json()["detail"]["reason"] == "no_build_to_verify"
    assert upstream.paths == [CODE_DOOR]


def test_a_card_with_no_tier_is_refused_for_every_action(client, upstream):
    """The tier supplies the payload, so there is nothing to send without one —
    the same rule the implicit promotion path applies."""
    card = _card(client, tier=None)

    for action in ("plan", "code", "test", "run"):
        resp = act(client, card["card_key"], action)
        assert resp.status_code == 409, action
        assert resp.json()["detail"]["reason"] in ("no_tier", "no_build_to_verify"), action
    assert upstream.calls == []


def test_a_live_stage_refuses_a_second_press(client, upstream):
    """The double-press guard: one dispatch, not two."""
    card = _card(client)
    assert act(client, card["card_key"], "code").status_code == 200

    resp = act(client, card["card_key"], "code")

    assert resp.status_code == 409
    assert resp.json()["detail"]["reason"] == "stage_already_running"
    assert upstream.paths == [CODE_DOOR], "the second press dispatched again"


def test_code_without_an_intake_project_is_refused_with_the_reason(
    cards, items, audit, upstream, monkeypatch
):
    """Both the code and test doors need a project_id the card has not got, so an
    unconfigured cockpit is told that rather than dispatching into nothing."""
    monkeypatch.setattr(card_intake, "get_settings", lambda: Settings(intake_project_id=None))
    client = build_client(cards, items, audit, upstream)
    card = _card(client)

    resp = act(client, card["card_key"], "code")

    assert resp.status_code == 409
    assert resp.json()["detail"]["reason"] == "no_intake_project"
    assert upstream.calls == []


def test_an_action_on_an_unknown_card_is_a_404(client):
    assert act(client, "FCT-nope", "plan").status_code == 404


# ── idempotency ───────────────────────────────────────────────────────────────


def test_a_completed_stage_is_skipped_not_rerun(client, upstream):
    """Re-invoking is a no-op with a reason, exactly as re-promoting a dispatched
    card is."""
    card = _card(client)
    act(client, card["card_key"], "code")
    complete(client, "aifactory", "ev-code")

    resp = act(client, card["card_key"], "code")

    assert resp.status_code == 200
    assert resp.json()["stage"]["dispatched"] is False
    assert resp.json()["stage"]["skipped"] == "stage_already_complete"
    assert upstream.paths == [CODE_DOOR], "a completed stage was dispatched twice"


def test_the_correlation_key_is_written_once_and_reused_by_later_stages(client, cards):
    """Write-once preserved: planning sets the key, and the build threads the SAME
    one rather than re-pointing the card at a new correlation."""
    card = _card(client, tier="hard")
    act(client, card["card_key"], "plan")
    joined = cards.get(card["card_key"]).correlation_key
    assert joined == "task-7"

    complete(client, "pfactory", "ev-plan")
    act(client, card["card_key"], "code")

    assert cards.get(card["card_key"]).correlation_key == joined


# ── the sequence ──────────────────────────────────────────────────────────────


def test_run_walks_plan_then_code_then_test_in_order(client, upstream, cards):
    """The whole point: one press, three stages, each advancing on the completion
    event that finished the previous one — no second orchestrator."""
    card = _card(client, tier="hard")

    resp = act(client, card["card_key"], "run")
    assert resp.status_code == 200, resp.text
    assert resp.json()["stage"]["sequence"] == ["plan", "code", "test"]
    assert upstream.paths == [PLAN_DOOR], "run must dispatch only the first stage"

    complete(client, "pfactory", "ev-plan")
    assert upstream.paths == [PLAN_DOOR, CODE_DOOR]

    complete(client, "aifactory", "ev-code")
    assert upstream.paths == [PLAN_DOOR, CODE_DOOR, TEST_DOOR]

    complete(client, "tfactory", "ev-test")
    runs = cards.get(card["card_key"]).stage_runs
    assert [runs[s]["status"] for s in ("plan", "code", "test")] == ["done", "done", "done"]
    assert cards.get(card["card_key"]).status == "done"


def test_a_sequenced_card_never_reads_done_before_its_last_stage(client, cards):
    """THE HONESTY PROPERTY. A completed stage is not a verdict while later stages
    are still owed: a card that flashed `done` the moment planning finished and
    then walked itself back when coding started would be lying to the board."""
    card = _card(client, tier="hard")
    act(client, card["card_key"], "run")

    complete(client, "pfactory", "ev-plan")
    assert cards.get(card["card_key"]).status == "in_progress"

    complete(client, "aifactory", "ev-code")
    assert cards.get(card["card_key"]).status == "in_progress", (
        "a build completing mid-sequence is not a verdict — test has not run"
    )

    complete(client, "tfactory", "ev-test")
    assert cards.get(card["card_key"]).status == "done"


def test_run_does_not_redispatch_a_stage_that_already_ran(client, upstream, cards):
    """MUTATION CHECK (b): break sequence idempotency and this test catches the
    double dispatch — `run` on a card whose plan is already complete must resume
    at code, not plan it again."""
    card = _card(client, tier="hard")
    act(client, card["card_key"], "plan")
    complete(client, "pfactory", "ev-plan")
    assert upstream.paths == [PLAN_DOOR]

    resp = act(client, card["card_key"], "run")

    assert resp.status_code == 200, resp.text
    assert resp.json()["stage"]["sequence"] == ["code", "test"]
    assert upstream.paths == [PLAN_DOOR, CODE_DOOR], "run re-planned an already-planned card"
    assert cards.get(card["card_key"]).stage_runs["plan"]["status"] == "done"


def test_run_during_a_stage_started_alone_says_that_nothing_follows(client, upstream):
    """#788: 'already in motion' was not true: build and test were not queued."""
    alone = _card(client, tier="hard")
    act(client, alone["card_key"], "plan")
    whole = _card(client, tier="hard")
    act(client, whole["card_key"], "run")

    def message(card):
        resp = act(client, card["card_key"], "run")
        assert resp.status_code == 409
        assert resp.json()["detail"]["reason"] == "stage_already_running"
        return resp.json()["detail"]["message"]

    assert "code and test are not queued" in message(alone)
    assert "Run again when it has completed" in message(alone)
    assert "already in motion" in message(whole)
    assert len(upstream.calls) == 2


def test_pressing_run_twice_dispatches_once(client, upstream):
    """Concurrent double-press: the second press finds a live stage and refuses."""
    card = _card(client)
    assert act(client, card["card_key"], "run").status_code == 200

    resp = act(client, card["card_key"], "run")

    assert resp.status_code == 409
    assert resp.json()["detail"]["reason"] == "stage_already_running"
    assert len(upstream.calls) == 1, "pressing run twice dispatched twice"


def test_a_failed_stage_stops_the_sequence_blocks_the_card_and_says_why(
    client, upstream, cards, audit
):
    """Fail-safe: the sequence stops, the card is blocked with the reason on the
    dispatch record, and the remaining stages stay queued so `run` can resume."""
    card = _card(client, tier="hard")
    act(client, card["card_key"], "run")

    complete(client, "pfactory", "ev-plan", status="failed")

    row = cards.get(card["card_key"])
    assert row.status == "blocked"
    assert row.stage_runs["plan"]["status"] == "failed"
    assert row.stage_runs["plan"]["detail"] == "failed"
    assert row.stage_runs["code"]["status"] == "queued", "the sequence must be resumable"
    assert upstream.paths == [PLAN_DOOR], "the sequence advanced past a failure"

    # And it resumes rather than restarting.
    resume = act(client, card["card_key"], "run")
    assert resume.json()["stage"]["sequence"] == ["plan", "code", "test"]
    assert upstream.paths == [PLAN_DOOR, PLAN_DOOR]


def test_a_dispatch_failure_blocks_the_card_and_is_surfaced_never_a_500(client, upstream, audit):
    """An unreachable factory is a blocked card with a reason and an ok=False audit
    entry — never a silent 'ready', never a 500."""
    card = _card(client)
    upstream.fail_at(CODE_DOOR)

    resp = act(client, card["card_key"], "code")

    assert resp.status_code == 200, "a dispatch failure must not 500 the request"
    assert resp.json()["stage"]["ok"] is False
    assert "dispatch failed" in resp.json()["stage"]["reason"]
    assert resp.json()["card"]["status"] == "blocked"
    assert resp.json()["card"]["stage_runs"]["code"]["status"] == "failed"
    failures = [e for e in audit.list() if e.kind == "dispatch_card" and not e.ok]
    assert len(failures) == 1
    assert failures[0].status_code == 500


def test_every_stage_action_is_audit_chained(client, audit):
    """Same chain, same shape as any other confirmed write."""
    card = _card(client, tier="hard")
    act(client, card["card_key"], "plan")

    dispatches = [e for e in audit.list() if e.kind == "dispatch_card"]
    assert len(dispatches) == 1
    assert dispatches[0].target_service == "pfactory"
    assert dispatches[0].ok is True
    assert audit.verify() == [], "the audit chain must stay intact"


def test_a_sequence_advance_is_audited_too(client, audit):
    """A stage nobody typed still leaves an entry — the board's history must not
    have a hole where the automatic advance was."""
    card = _card(client, tier="hard")
    act(client, card["card_key"], "run")
    complete(client, "pfactory", "ev-plan")

    # audit.list() is newest-first, so reverse it to read the chain in order.
    dispatches = [e for e in reversed(audit.list()) if e.kind == "dispatch_card"]
    assert [e.target_service for e in dispatches] == ["pfactory", "aifactory"]
    assert dispatches[1].actor == "cfactory-sequence"


@pytest.fixture
def tenants_on(monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    yield
    monkeypatch.delenv("CFACTORY_MULTI_TENANT")
    config.reset_settings()


@pytest.mark.parametrize("bound", [None, "acme"], ids=["unbound", "bound"])
@pytest.mark.asyncio
async def test_an_upstream_advance_is_audited_for_the_cards_tenant(  # noqa: PLR0913 - fixtures
    cards,
    items,
    audit,
    upstream,
    monkeypatch,
    bound,
    tenants_on,  # noqa: ARG001
):
    """#679: the audit row names the card's tenant. A socket with no org binding
    is the default tenant's (#709)."""
    settings = Settings(intake_project_id="proj-1", multi_tenant=True)
    monkeypatch.setattr(card_intake, "get_settings", lambda: settings)
    monkeypatch.setattr(upstream_ws, "get_cards_store", lambda: cards)
    monkeypatch.setattr(upstream_ws, "get_audit_store", lambda: audit)
    monkeypatch.setattr(
        upstream_ws,
        "apply_status",
        partial(card_intake.apply_status, transport=upstream.transport()),
    )
    owner = cards.scoped(bound or "default")
    card = owner.create(CardCreate(title="t", acceptance_criteria=["AC#1: x"], tier="hard"))
    card_intake.start_sequence(owner, card, settings=settings, transport=upstream.transport())
    raw = json.dumps(
        {"id": "ev-plan", "correlation_key": "task-7", "task_id": "task-7", "status": "completed"}
    )

    await upstream_ws.handle_message(Service.PFACTORY, raw, items, ConnectionManager(), bound)

    assert [e.kind for e in audit.scoped(owner.tenant).list()] == ["dispatch_card"]
    assert audit.scoped("globex").list() == []


# ── REST and MCP agree ────────────────────────────────────────────────────────


@pytest.mark.parametrize(("action", "door"), [("plan", PLAN_DOOR), ("code", CODE_DOOR)])
def test_mcp_stage_tool_dispatches_through_the_same_door_as_rest(client, upstream, action, door):
    card = _card(client)

    payload = act_mcp(client, card["card_key"], action)

    assert upstream.paths == [door]
    assert payload["stage"]["dispatched"] is True
    assert payload["card"]["stage_runs"][action]["status"] == "dispatched"


def test_mcp_refuses_an_impossible_transition_with_the_same_reason_as_rest(client, upstream):
    """Parity is about behaviour, not just about a tool existing: the refusal codes
    must match, because they both come from the one rule set in card_ops."""
    card = _card(client)

    payload = act_mcp(client, card["card_key"], "test")

    assert payload["reason"] == "no_build_to_verify"
    assert upstream.calls == []


def test_mcp_run_is_idempotent_exactly_as_rest_is(client, upstream):
    card = _card(client)
    act_mcp(client, card["card_key"], "run")

    second = act_mcp(client, card["card_key"], "run")

    assert second["reason"] == "stage_already_running"
    assert len(upstream.calls) == 1


def test_a_stage_dispatched_over_mcp_is_visible_over_rest(client, cards):
    """One store, one dispatch record: the surfaces cannot disagree about what the
    factory was asked to do."""
    card = _card(client)
    act_mcp(client, card["card_key"], "code")

    over_rest = client.get(f"/api/cards/{card['card_key']}").json()

    assert over_rest["stage_runs"]["code"]["status"] == "dispatched"
    assert over_rest["stage_runs"]["code"]["service"] == "aifactory"
    assert over_rest["correlation_key"] == "task-7"


# ── run identity and the exact-run stop (#584) ────────────────────────────────

STOP_PATH = "/api/tasks/task-7/stop"
SESSION_PATH = "/api/plan/sessions/task-7"
DISCARD_PATH = f"{SESSION_PATH}/discard"


def _entry(cards, card_key: str, stage: str = "code") -> dict:
    return cards.get(card_key).stage_runs[stage]


def _identity(entry: dict, stage: str = "code", **over) -> dict:
    return {
        "repository_id": entry.get("repository_id"),
        "stage": stage,
        "run_id": entry["run_id"],
        "expected_revision": entry["revision"],
        **over,
    }


def stop(client, card_key: str, entry: dict, stage: str = "code", **over) -> dict:
    resp = client.post(f"/api/cards/{card_key}/actions/stop", json=_identity(entry, stage, **over))
    assert resp.status_code == 200, resp.text
    return resp.json()


def call_mcp(client, name: str, arguments: dict) -> dict:
    resp = client.post(
        "/mcp",
        headers=MCP_AUTH,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


def _relay_done(cards, card_key: str, stage: str = "code") -> None:
    """Age the last stop relay past the grace period, as waiting 15 s would."""
    aged = {**_entry(cards, card_key, stage), "stop_relay_at": "2020-01-01T00:00:00+00:00"}
    cards.update(card_key, {"stage_runs": {**cards.get(card_key).stage_runs, stage: aged}})


def _coded(client, cards, **card) -> tuple[str, dict]:
    """A card whose code stage is dispatched, and that entry."""
    key = _card(client, **card)["card_key"]
    act(client, key, "code")
    return key, _entry(cards, key)


def test_update_stage_runs_is_a_locked_read_merge_write(client, cards):
    key = _card(client)["card_key"]
    before = cards.get(key)

    assert cards.update_stage_runs(key, lambda _runs: None) == before
    assert cards.update_stage_runs("FCT-404", lambda runs: (runs, {})) is None

    cards.update(key, {"stage_runs": {"plan": {"status": "queued"}}})
    seen = {}

    def mutate(runs):
        seen.update(runs)  # the row's CURRENT value, not the stale `before`
        return {**runs, "code": {"status": "queued"}}, {"status": "blocked"}

    after = cards.update_stage_runs(key, mutate)
    assert seen == {"plan": {"status": "queued"}}
    assert set(after.stage_runs) == {"plan", "code"}
    assert cards.get(key).status == "blocked"


def test_a_dispatched_stage_carries_its_run_identity(client, cards):
    _, entry = _coded(client, cards)

    assert entry["status"] == "dispatched"
    assert entry["run_id"]
    assert entry["revision"] == 1
    assert entry["upstream_id"] == "task-7"
    assert entry["repository_id"] is None, "this tenant has no repository rows"


def test_run_gives_each_stage_its_own_run_and_keeps_it_through_dispatch(client, cards, upstream):
    key = _card(client, tier="hard")["card_key"]
    upstream.fail_at(PLAN_DOOR)
    act(client, key, "run")
    failed = cards.get(key).stage_runs
    assert len({failed[s]["run_id"] for s in ("plan", "code", "test")}) == 3
    # queued (revision 1) -> failed is the SAME attempt at a higher revision.
    assert failed["plan"]["status"] == "failed"
    assert failed["plan"]["revision"] == 2
    del upstream.overrides[PLAN_DOOR]

    act(client, key, "run")
    plan = _entry(cards, key, "plan")
    assert plan["run_id"] != failed["plan"]["run_id"]
    assert plan["status"] == "dispatched"
    assert plan["revision"] == 2
    assert plan["history"][0]["run_id"] == failed["plan"]["run_id"]
    assert plan["history"][0]["status"] == "failed"


def test_history_keeps_five_attempts_and_never_nests(client, cards, upstream):
    key = _card(client)["card_key"]
    upstream.fail_at(CODE_DOOR)
    for _ in range(7):
        act(client, key, "code")

    entry = _entry(cards, key)
    assert entry["revision"] == 1
    assert len(entry["history"]) == 5
    assert all("history" not in item for item in entry["history"])


def test_a_stale_writer_changes_nothing(client, cards, upstream):
    key = _card(client)["card_key"]
    upstream.fail_at(CODE_DOOR)
    act(client, key, "code")
    stale = cards.get(key)
    act(client, key, "code")  # another attempt replaces the entry
    current = cards.get(key)

    card_intake._write_runs(cards, stale, {"code": {"status": "done"}}, status="done")

    assert cards.get(key) == current


def test_an_entry_without_a_run_id_still_settles(client, cards):
    key = _card(client)["card_key"]
    legacy = {"service": "aifactory", "status": "dispatched", "ref": "task-7"}
    cards.update(key, {"stage_runs": {"code": legacy}, "correlation_key": "task-7"})

    complete(client, "aifactory", "ev-legacy")

    entry = _entry(cards, key)
    assert entry["status"] == "done"
    assert "revision" not in entry


def _dispatch_code(client, cards, upstream, stale):
    return card_intake.dispatch_stage(
        cards,
        stale,
        card_intake.Stage.CODE,
        settings=Settings(intake_project_id="proj-1"),
        transport=upstream.transport(),
    )


def test_a_dispatch_that_read_the_card_before_a_stop_is_superseded(client, cards, upstream):
    key = _card(client)["card_key"]
    before_queue = cards.get(key)
    act(client, key, "run")  # low tier still runs the full sequence: plan dispatched
    queued = cards.get(key)
    entry = queued.stage_runs["code"]
    assert stop(client, key, entry)["outcome"] == "stopped"

    for stale in (before_queue, queued):  # read before the queue; read while queued
        result = _dispatch_code(client, cards, upstream, stale)
        assert result["dispatched"] is False
        assert result["ok"] is False
        assert result["reason"].startswith("superseded")
        assert _entry(cards, key)["status"] == "stopped"
        assert cards.get(key).status == "blocked"


def test_the_dispatch_time_repository_is_recorded(client, cards, upstream):
    from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate  # noqa: PLC0415

    connection = cards.create_connection(GitConnectionCreate(provider="github"))
    one, two = (
        cards.create_repository(
            connection.id, GitRepositoryCreate(project=p, aifactory_project_id="proj-1")
        ).id
        for p in ("o/one", "o/two")
    )
    key = _card(client)["card_key"]
    act(client, key, "run")
    assert _entry(cards, key)["repository_id"] == one, "the tenant default at queue time"

    def moved(runs):  # the plan too, or its approval is not good for the new one (#764)
        runs["plan"]["repository_id"] = two
        return runs, {"repository_id": two}

    cards.update_stage_runs(key, moved)
    complete(client, "pfactory", "ev-plan")  # advances: code is dispatched now
    assert _entry(cards, key)["status"] == "dispatched"
    assert _entry(cards, key)["repository_id"] == two

    cards.update(key, {"repository_id": one})
    assert _entry(cards, key)["repository_id"] == two, "a dispatched entry does not move"
    # The stop is matched against the attempt's repository, not the card's.
    entry = _entry(cards, key)
    assert stop(client, key, entry, repository_id=one)["reason"] == "run_not_found"
    assert stop(client, key, entry)["outcome"] == "stopped"

    # A card that names no repository resolves through its issue's project.
    other = _card(client, issue_ref="o/two#9")["card_key"]
    assert cards.repository_id_for_card(cards.get(other)) == two


def test_dispatch_keeps_the_repository_used_to_prepare_its_target(
    client, cards, upstream, monkeypatch
):
    from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate  # noqa: PLC0415

    connection = cards.create_connection(GitConnectionCreate(provider="github"))
    first, second = (
        cards.create_repository(
            connection.id, GitRepositoryCreate(project=f"o/{name}", aifactory_project_id=name)
        )
        for name in ("first", "second")
    )
    key = _card(client)["card_key"]
    prepare = card_intake.prepare_stage

    def prepare_then_switch(*args, **kwargs):
        action = prepare(*args, **kwargs)
        cards.set_default_repository(second.id)
        return action

    monkeypatch.setattr(card_intake, "prepare_stage", prepare_then_switch)
    assert act(client, key, "code").json()["stage"]["dispatched"] is True
    assert upstream.payload_for(CODE_DOOR)["project_id"] == "first"
    assert _entry(cards, key)["repository_id"] == first.id


def test_stopping_a_running_plan_holds_the_rest_of_the_sequence(client, cards, upstream):
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    upstream.fail_at(DISCARD_PATH, 503)
    answer = stop(client, key, _entry(cards, key, "plan"), "plan")
    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")

    for action in ("plan", "run"):
        refused = act(client, key, action)
        assert refused.status_code == 409
        assert refused.json()["detail"]["reason"] == "stage_stopping"

    complete(client, "pfactory", "ev-stuck", status="stuck")
    assert _entry(cards, key, "plan")["status"] == "stopping", "stuck is not an end"

    complete(client, "pfactory", "ev-plan")
    row = cards.get(key)
    assert row.stage_runs["plan"]["status"] == "stopped"
    assert row.stage_runs["plan"]["detail"] == "upstream ended: completed"
    assert row.stage_runs["code"]["status"] == "queued"
    assert row.status == "blocked"
    assert CODE_DOOR not in upstream.paths, "a stopped sequence must not advance"


def test_an_unsent_stop_is_not_audited_as_succeeded(
    client: TestClient, cards: CardStore, audit: AuditStore, upstream: Upstream
) -> None:
    """No stop is sent when the session cannot be read, and the trail says so (#640)."""
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    upstream.fail_at(SESSION_PATH, 503)
    answer = stop(client, key, _entry(cards, key, "plan"), "plan")
    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")
    assert upstream.paths == [PLAN_DOOR, SESSION_PATH]
    assert _entry(cards, key, "plan")["status"] == "stopping"

    (entry,) = (row for row in audit.list() if row.kind == "stop_card_stage")
    assert (entry.status_code, entry.ok) == (503, False)
    assert audit.verify() == []


def test_a_late_completion_does_not_revive_a_stopped_stage(client, cards):
    key, entry = _coded(client, cards)
    assert stop(client, key, entry)["outcome"] == "stopped"

    complete(client, "aifactory", "ev-late")

    row = cards.get(key)
    assert row.stage_runs["code"]["status"] == "stopped"
    assert row.status == "blocked"


def test_a_stop_landing_during_a_completion_event_is_not_overwritten(
    client, cards, upstream, monkeypatch
):
    """The status write checks for a stop in the same locked call (#584)."""
    key = _card(client)["card_key"]
    act(client, key, "code")
    act(client, key, "plan")  # a second stage in flight, the one stopped mid-event
    plan = _entry(cards, key, "plan")
    upstream.fail_at(DISCARD_PATH, 503)
    advance = card_intake._advance

    def advance_then_stop(store, card, **kwargs):
        result = advance(store, card, **kwargs)
        card_intake.stop_stage(
            store,
            result,
            card_intake.Stage.PLAN,
            plan["run_id"],
            plan["revision"],
            repository_id=None,
            transport=upstream.transport(),
        )
        return result

    monkeypatch.setattr(card_intake, "_advance", advance_then_stop)
    complete(client, "aifactory", "ev-code")

    row = cards.get(key)
    assert row.stage_runs["plan"]["status"] == "stopping"
    assert row.status != "done"


def test_stop_of_a_dispatched_run_relays_once_and_blocks_the_card(client, cards, upstream, audit):
    key, entry = _coded(client, cards)

    answer = stop(client, key, entry)

    assert answer == {
        "repository_id": None,
        "card_key": key,
        "stage": "code",
        "run_id": entry["run_id"],
        "revision": entry["revision"] + 2,  # reserved, then confirmed
        "outcome": "stopped",
        "reason": None,
    }
    assert upstream.paths.count(STOP_PATH) == 1
    row = cards.get(key)
    assert row.stage_runs["code"]["status"] == "stopped"
    assert row.status == "blocked"
    recorded = [e for e in audit.list() if e.kind == "stop_card_stage"]
    assert [e.target_service for e in recorded] == ["aifactory"]


def test_stop_audit_is_committed_with_the_reservation_and_completed_in_place(
    client, cards, audit, monkeypatch
):
    key, entry = _coded(client, cards)
    relay = card_intake._relay_stop
    record = audit.record
    reserved = []

    def fail_after_insert(**kwargs):
        record(**kwargs)
        raise RuntimeError("audit interrupted")

    def check_before_relay(*args, **kwargs):
        stored = _entry(cards, key)
        assert stored["status"] == "stopping"
        assert stored["revision"] == entry["revision"] + 1
        (pending,) = (row for row in audit.list() if row.kind == "stop_card_stage")
        assert (pending.status_code, pending.ok) == (0, False)
        reserved.append(pending)
        response = act(client, _card(client)["card_key"], "plan")
        assert response.json()["stage"]["dispatched"] is True
        return relay(*args, **kwargs)

    monkeypatch.setattr(card_intake, "_relay_stop", check_before_relay)
    with monkeypatch.context() as patch:
        patch.setattr(audit, "record", fail_after_insert)
        with pytest.raises(RuntimeError, match="audit interrupted"):
            stop(client, key, entry)
    assert _entry(cards, key) == entry
    assert all(row.kind != "stop_card_stage" for row in audit.list())

    assert stop(client, key, entry)["outcome"] == "stopped"
    (completed,) = (row for row in audit.list() if row.kind == "stop_card_stage")
    assert (completed.id, completed.entry_hash) == (reserved[0].id, reserved[0].entry_hash)
    assert (completed.status_code, completed.ok) == (200, True)
    assert audit.verify() == []


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"run_id": "not-this-run"}, "run_not_found"),
        ({"repository_id": 7}, "run_not_found"),
        ({"expected_revision": 0}, "revision_mismatch"),
        ({"expected_revision": 99}, "revision_mismatch"),
    ],
)
def test_a_stale_identity_stops_nothing_on_either_surface(  # noqa: PLR0913 — fixtures
    client, cards, upstream, audit, over, reason
):
    key, entry = _coded(client, cards)
    before, calls = cards.get(key), list(upstream.paths)

    rest = stop(client, key, entry, **over)
    over_mcp = call_mcp(
        client, "cfactory_stop_card_stage", {"card_key": key, **_identity(entry, **over)}
    )

    assert rest == over_mcp
    assert (rest["outcome"], rest["reason"]) == ("refused", reason)
    assert upstream.paths == calls
    assert cards.get(key) == before
    assert "stop_card_stage" not in {e.kind for e in audit.list()}, "a refusal is not audited"


@pytest.mark.parametrize("revision", [True, 1.0, "1"])
def test_a_wrong_typed_revision_stops_nothing(client, cards, upstream, revision):
    key, entry = _coded(client, cards)
    assert entry["revision"] == 1
    calls = list(upstream.paths)
    body = _identity(entry, expected_revision=revision)

    direct = card_intake.stop_stage(
        cards, cards.get(key), card_intake.Stage.CODE, entry["run_id"], revision, repository_id=None
    )
    over_mcp = call_mcp(client, "cfactory_stop_card_stage", {"card_key": key, **body})
    rest = client.post(f"/api/cards/{key}/actions/stop", json=body)

    assert direct["outcome"] == "refused"
    assert over_mcp.get("outcome", "refused") == "refused"
    assert rest.status_code == 422
    assert upstream.paths == calls
    assert _entry(cards, key)["status"] == "dispatched"


def test_stop_of_a_queued_run_needs_no_relay(client, cards, upstream):
    key = _card(client)["card_key"]
    act(client, key, "run")

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert (answer["outcome"], answer["reason"]) == ("stopped", None)
    assert _entry(cards, key, "test")["detail"] == "stopped before dispatch"
    assert cards.get(key).status == "blocked"
    assert STOP_PATH not in upstream.paths


def test_an_unconfirmed_stop_stays_stopping_and_is_retried_only_after_the_grace(
    client, cards, upstream
):
    key, entry = _coded(client, cards)
    upstream.fail_at(STOP_PATH)

    first = stop(client, key, entry)
    assert (first["outcome"], first["reason"]) == ("stop_accepted", "upstream_unconfirmed")
    stopping = _entry(cards, key)
    assert stopping["status"] == "stopping"
    assert first["revision"] == stopping["revision"]

    again = stop(client, key, stopping)
    assert (again["outcome"], again["reason"]) == ("refused", "stop_in_progress")
    assert upstream.paths.count(STOP_PATH) == 1

    aged = {**stopping, "stop_relay_at": "2020-01-01T00:00:00+00:00"}
    cards.update(key, {"stage_runs": {"code": aged}})
    del upstream.overrides[STOP_PATH]
    assert stop(client, key, stopping)["outcome"] == "stopped"
    late = stop(client, key, stopping)  # a second caller reusing that revision
    assert (late["outcome"], late["reason"]) == ("refused", "revision_mismatch")
    assert upstream.paths.count(STOP_PATH) == 2


def test_not_running_confirms_a_code_stop_but_not_a_test_stop(client, cards, upstream):
    upstream.overrides[STOP_PATH] = (404, {"detail": "Task is not running"})
    key, entry = _coded(client, cards)

    code = stop(client, key, entry)
    assert (code["outcome"], code["reason"]) == ("stopped", "upstream_not_running")
    assert _entry(cards, key)["detail"] == "upstream_not_running"


def test_not_running_does_not_confirm_a_test_stop(client, cards, upstream):
    """TFactory answers 404 while its ingest planner still runs, so it proves nothing."""
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")
    act(client, key, "test")
    upstream.overrides[STOP_PATH] = (404, {"detail": "Task is not running"})

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_not_running")
    assert _entry(cards, key, "test")["status"] == "stopping"


def test_a_stop_confirmed_by_not_running_is_audited_as_succeeded(
    client: TestClient, cards: CardStore, audit: AuditStore, upstream: Upstream
) -> None:
    """The stage is stopped, so the trail says so and keeps the upstream's 404 (#643)."""
    upstream.overrides[STOP_PATH] = (404, {"detail": "Task is not running"})
    key, entry = _coded(client, cards)

    assert stop(client, key, entry)["outcome"] == "stopped"

    (recorded,) = (row for row in audit.list() if row.kind == "stop_card_stage")
    assert (recorded.status_code, recorded.ok) == (404, True)
    assert audit.verify() == []


def test_an_unconfirmed_stop_is_audited_as_failed(
    client: TestClient, cards: CardStore, audit: AuditStore, upstream: Upstream
) -> None:
    upstream.fail_at(STOP_PATH)
    key, entry = _coded(client, cards)

    assert stop(client, key, entry)["outcome"] == "stop_accepted"

    (recorded,) = (row for row in audit.list() if row.kind == "stop_card_stage")
    assert recorded.status_code >= 500 and recorded.ok is False


def test_a_run_with_no_upstream_id_is_reserved_without_a_request(client, cards, upstream):
    upstream.overrides[CODE_DOOR] = (200, {"spec_id": "003-x", "correlation_key": "o/r#42"})
    key, entry = _coded(client, cards)
    assert entry["upstream_id"] is None

    answer = stop(client, key, entry)

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "no_upstream_id")
    assert upstream.paths == [CODE_DOOR]
    assert _entry(cards, key)["status"] == "stopping"


def test_a_stopped_attempt_stays_readable_after_a_newer_one(client, cards, upstream):
    """`stopped` is not `done`: `run` starts a new attempt, and the stopped one
    is still readable by its identity over both surfaces."""
    key, entry = _coded(client, cards)
    stopped = stop(client, key, entry)
    # While the relay may still be on its way, no new attempt can reuse the task id.
    assert act(client, key, "run").json()["detail"]["reason"] == "stage_stopping"
    assert act(client, key, "code").json()["detail"]["reason"] == "stage_stopping"
    _relay_done(cards, key)
    act(client, key, "run")
    newer = _entry(cards, key)
    assert newer["run_id"] != entry["run_id"]
    assert newer["status"] == "queued"
    calls = list(upstream.paths)

    old = stop(client, key, entry, expected_revision=stopped["revision"])
    assert (old["outcome"], old["reason"]) == ("refused", "already_terminal")
    assert upstream.paths == calls

    arguments = {"repository_id": None, "card_key": key, "stage": "code", "run_id": entry["run_id"]}
    rest = client.get(f"/api/cards/{key}/stages/code/runs/{entry['run_id']}")
    assert rest.status_code == 200, rest.text
    assert rest.json() == call_mcp(client, "cfactory_get_card_stage_run", arguments)
    assert rest.json() == {
        **arguments,
        "revision": stopped["revision"],
        "status": "stopped",
        "service": "aifactory",
        "dispatched_at": entry["dispatched_at"],
        "detail": None,
        "current": False,
    }
    current = client.get(f"/api/cards/{key}/stages/code/runs/{newer['run_id']}").json()
    assert current["current"] is True

    wrong = client.get(f"/api/cards/{key}/stages/code/runs/{entry['run_id']}?repository_id=7")
    assert wrong.status_code == 409
    assert wrong.json()["detail"]["reason"] == "run_not_found"
    assert (
        call_mcp(client, "cfactory_get_card_stage_run", {**arguments, "repository_id": 7})["reason"]
        == "run_not_found"
    )
    assert client.get(f"/api/cards/{key}/stages/nope/runs/x").status_code == 422


def test_stop_returns_the_settled_attempt_after_a_newer_one_replaces_it(client, cards, monkeypatch):
    key, entry = _coded(client, cards)
    relay = card_intake._relay_stop

    def relay_then_replace(*args, **kwargs):
        result = relay(*args, **kwargs)
        complete(client, "aifactory", "ev-stopped")
        _relay_done(cards, key)
        assert act(client, key, "code").json()["stage"]["dispatched"] is True
        return result

    monkeypatch.setattr(card_intake, "_relay_stop", relay_then_replace)
    answer = stop(client, key, entry)
    current = _entry(cards, key)
    assert current["run_id"] != entry["run_id"]
    historical = current["history"][0]
    assert historical["run_id"] == entry["run_id"]
    assert historical["status"] == "stopped"
    assert (answer["outcome"], answer["revision"]) == ("stopped", historical["revision"])


def test_mcp_stop_answers_exactly_as_rest_does(client, cards, upstream, audit):
    key, entry = _coded(client, cards)

    answer = call_mcp(client, "cfactory_stop_card_stage", {"card_key": key, **_identity(entry)})

    assert (answer["outcome"], answer["reason"]) == ("stopped", None)
    assert set(answer) == {
        "repository_id",
        "card_key",
        "stage",
        "run_id",
        "revision",
        "outcome",
        "reason",
    }
    assert upstream.paths.count(STOP_PATH) == 1
    assert [e.kind for e in audit.list()].count("stop_card_stage") == 1


def test_a_sequence_started_from_a_card_read_before_a_stop_dispatches_nothing(
    client, cards, upstream
):
    """Diff review: the queue write is dropped for the stopped stage, so the
    stale `run` must not go on to dispatch."""
    key = _card(client)["card_key"]
    upstream.fail_at(PLAN_DOOR)
    act(client, key, "run")  # plan failed; code and test stay queued
    del upstream.overrides[PLAN_DOOR]
    stale = cards.get(key)
    assert stop(client, key, stale.stage_runs["code"])["outcome"] == "stopped"
    calls = list(upstream.paths)

    result = card_intake.start_sequence(
        cards, stale, settings=Settings(intake_project_id="proj-1"), transport=upstream.transport()
    )

    assert result["refused"] == "superseded"
    assert upstream.paths == calls
    after = cards.get(key)
    assert after.stage_runs["code"]["status"] == "stopped"
    assert after.stage_runs["plan"] == stale.stage_runs["plan"], "all or nothing"
    assert after.stage_runs["test"] == stale.stage_runs["test"]
    assert after.status == "blocked"


def test_another_stages_write_cannot_unblock_a_stopped_card(client, cards):
    """Diff review: a dispatch that was in flight while a queued stage was
    stopped records itself but leaves the card blocked."""
    key = _card(client)["card_key"]
    act(client, key, "run")
    in_flight = cards.get(key)
    assert stop(client, key, in_flight.stage_runs["test"], "test")["outcome"] == "stopped"

    card_intake._write_runs(cards, in_flight, {"plan": {"status": "done"}}, status="in_progress")

    row = cards.get(key)
    assert row.stage_runs["plan"]["status"] == "done"
    assert row.status == "blocked"


def test_mcp_does_not_read_a_missing_repository_id_as_null(client, cards, upstream):
    key, entry = _coded(client, cards)
    arguments = {"card_key": key, **_identity(entry)}
    del arguments["repository_id"]
    calls = list(upstream.paths)

    answer = call_mcp(client, "cfactory_stop_card_stage", arguments)

    assert (answer["outcome"], answer["reason"]) == ("refused", "run_not_found")
    assert upstream.paths == calls


def test_a_completion_that_read_the_card_before_a_stop_still_settles_it(client, cards, upstream):
    """Diff review round 2: the event is not delivered twice, so a stop reserved
    after the handler read the card must not leave the run `stopping` for good."""
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "plan")
    before_stop = cards.get(key)
    upstream.fail_at("/api/plan/sessions/task-7/discard", 503)
    stop(client, key, before_stop.stage_runs["plan"], "plan")
    assert _entry(cards, key, "plan")["status"] == "stopping"

    card_intake._settle(cards, before_stop, _plan_event())

    assert _entry(cards, key, "plan")["status"] == "stopped"
    assert cards.get(key).status == "blocked"


def _plan_event(status: str = "completed"):
    item = type("Item", (), {})()
    for service in ("pfactory", "aifactory", "tfactory"):
        setattr(item, service, type("Slice", (), {"status": None})())
    item.pfactory.status = status
    return item


def test_promotion_to_ready_sends_nothing_while_a_stop_relay_may_be_in_flight(
    client, cards, upstream
):
    """Diff review round 3: every dispatch path goes through `_send`, which holds."""
    key, entry = _coded(client, cards)
    assert stop(client, key, entry)["outcome"] == "stopped"
    calls = list(upstream.paths)

    result = card_intake.dispatch_card(
        cards,
        cards.get(key),
        settings=Settings(intake_project_id="proj-1"),
        transport=upstream.transport(),
    )

    assert result["dispatched"] is False
    assert result["reason"].startswith("superseded")
    assert upstream.paths == calls
    assert _entry(cards, key)["run_id"] == entry["run_id"]


def test_a_relay_reserved_too_long_ago_is_not_sent(client, cards, upstream, monkeypatch):
    """Diff review round 3: a paused worker must not send a stop after the grace
    period could have let a new attempt reuse the task id."""
    key, entry = _coded(client, cards)
    monkeypatch.setattr(card_intake, "_STOP_RELAY_SEND_WINDOW_S", -1)

    answer = stop(client, key, entry)

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")
    assert STOP_PATH not in upstream.paths
    assert _entry(cards, key)["status"] == "stopping"


def test_a_completion_does_not_settle_an_attempt_it_never_saw(client, cards, upstream):
    """Diff review round 3: the event's handler read attempt A; attempt B replaced
    it meanwhile and must not be settled by A's completion."""
    key = _card(client, tier="hard")["card_key"]
    upstream.fail_at(PLAN_DOOR)
    act(client, key, "plan")
    saw_a = cards.get(key)
    del upstream.overrides[PLAN_DOOR]
    act(client, key, "plan")  # attempt B, dispatched

    card_intake._settle(cards, saw_a, _plan_event())

    assert _entry(cards, key, "plan")["status"] == "dispatched"


REFUSAL = "The verify Job is being started; it cannot be stopped"


def _testing(client, cards, upstream) -> str:
    """A card whose test stage is dispatched, with TFactory set to refuse a stop."""
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")
    act(client, key, "test")
    upstream.overrides[STOP_PATH] = (409, {"detail": REFUSAL})
    return key


def test_a_refused_stop_leaves_the_run_as_it_was(client, cards, upstream):
    key = _testing(client, cards, upstream)
    entry = {**_entry(cards, key, "test"), "detail": "sent"}
    # A status the release would not derive itself, so a needless write shows.
    stage_runs = {**cards.get(key).stage_runs, "test": entry}
    cards.update(key, {"status": "blocked", "stage_runs": stage_runs})
    before = ("blocked", entry["status"])

    answer = stop(client, key, entry, "test")

    after = _entry(cards, key, "test")
    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert answer["detail"] == REFUSAL
    assert answer["revision"] == after["revision"] > entry["revision"]
    assert (cards.get(key).status, after["status"]) == before
    assert after["detail"] == "sent"
    complete(client, "tfactory", "ev-test")
    assert (cards.get(key).status, _entry(cards, key, "test")["status"]) == ("done", "done")


def test_a_refused_stop_is_reported_over_mcp(client, cards, upstream):
    key = _testing(client, cards, upstream)
    upstream.overrides[STOP_PATH] = (409, {"detail": "x" * 600})
    arguments = {"card_key": key, **_identity(_entry(cards, key, "test"), "test")}

    answer = call_mcp(client, "cfactory_stop_card_stage", arguments)

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert answer["detail"] == "x" * 500


@pytest.mark.parametrize("case", [("completed", "done", "done"), ("failed", "failed", "blocked")])
def test_a_verdict_during_a_refused_stop_is_restored(client, cards, upstream, monkeypatch, case):
    verdict, stage_is, card_is = case
    key = _testing(client, cards, upstream)
    real = card_intake.execute_action

    def verdict_first(action, **kwargs):
        complete(client, "tfactory", "ev-test", status=verdict)
        return real(action, **kwargs)

    monkeypatch.setattr(card_intake, "execute_action", verdict_first)

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    entry = _entry(cards, key, "test")
    assert (answer["outcome"], answer["revision"]) == ("refused", entry["revision"])
    assert (entry["status"], cards.get(key).status) == (stage_is, card_is)


def test_a_refused_retry_leaves_an_unconfirmed_stop_stopping(client, cards, upstream):
    key = _testing(client, cards, upstream)
    upstream.overrides[STOP_PATH] = (500, {"error": "boom"})
    stop(client, key, _entry(cards, key, "test"), "test")
    _relay_done(cards, key, "test")
    upstream.overrides[STOP_PATH] = (409, {"detail": REFUSAL})

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert answer["outcome"] == "refused"
    assert _entry(cards, key, "test")["status"] == "stopping"


@pytest.mark.parametrize("case", [(False, "queued", "in_progress"), (True, "stopped", "blocked")])
def test_a_refused_stop_settles_the_card_by_its_other_stages(
    client, cards, upstream, monkeypatch, case
):
    stop_test, test_is, card_is = case
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    complete(client, "pfactory", "ev-plan")
    if stop_test:
        stop(client, key, _entry(cards, key, "test"), "test")
    upstream.overrides[STOP_PATH] = (409, {"detail": REFUSAL})
    real = card_intake.execute_action

    def verdict_first(action, **kwargs):
        complete(client, "aifactory", "ev-code")
        return real(action, **kwargs)

    monkeypatch.setattr(card_intake, "execute_action", verdict_first)

    stop(client, key, _entry(cards, key))

    assert (_entry(cards, key)["status"], cards.get(key).status) == ("done", card_is)
    assert _entry(cards, key, "test")["status"] == test_is


def test_a_late_refusal_does_not_release_a_newer_reservation(client, cards, upstream, monkeypatch):
    key = _testing(client, cards, upstream)
    real = card_intake.execute_action
    calls = []

    def second_stop_first(action, **kwargs):
        calls.append(action)
        if len(calls) == 1:
            # Another call takes the reservation over while the first relay is out.
            _relay_done(cards, key, "test")
            stop(client, key, _entry(cards, key, "test"), "test")
        return real(action, **kwargs)

    monkeypatch.setattr(card_intake, "execute_action", second_stop_first)

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert len(calls) == 2
    assert answer["outcome"] == "refused"
    assert _entry(cards, key, "test")["status"] == "stopping"


def test_a_stop_confirmed_during_a_refusal_is_a_stop(client, cards, upstream, monkeypatch):
    key = _testing(client, cards, upstream)
    real = card_intake.execute_action
    calls = []

    def confirmed_first(action, **kwargs):
        calls.append(action)
        if len(calls) == 1:
            _relay_done(cards, key, "test")
            del upstream.overrides[STOP_PATH]
            stop(client, key, _entry(cards, key, "test"), "test")
            upstream.overrides[STOP_PATH] = (409, {"detail": REFUSAL})
        return real(action, **kwargs)

    monkeypatch.setattr(card_intake, "execute_action", confirmed_first)

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert len(calls) == 2
    assert answer["outcome"] == "stopped"
    assert "detail" not in answer
    assert _entry(cards, key, "test")["status"] == "stopped"


@pytest.mark.parametrize("body", ["busy", {"detail": ["busy"]}, {"detail": ""}])
def test_a_refusal_without_a_sentence_has_no_detail(client, cards, upstream, audit, body):
    key = _testing(client, cards, upstream)
    upstream.overrides[STOP_PATH] = (409, body)

    answer = stop(client, key, _entry(cards, key, "test"), "test")

    assert (answer["outcome"], answer["reason"]) == ("refused", "upstream_refused")
    assert "detail" not in answer
    assert audit.verify() == []


# ── a person ends a stop the factory never confirmed (#696) ──────────────────


def _test_dispatched(client, cards) -> tuple[str, dict]:
    """A card whose test stage is dispatched, and that entry."""
    key, code = _coded(client, cards)
    # AIFactory's event carries the id its intake answered.
    complete(client, "aifactory", "ev-code", task_id=code["upstream_id"])
    act(client, key, "test")
    return key, _entry(cards, key, "test")


def _unconfirmed(client, cards, upstream, code: int) -> str:
    """A test stage left ``stopping`` by a stop answered ``code``, grace over."""
    key, entry = _test_dispatched(client, cards)
    upstream.fail_at(STOP_PATH, code)
    assert stop(client, key, entry, "test")["outcome"] == "stop_accepted"
    _relay_done(cards, key, "test")
    return key


def _age_first_stop(cards, key: str) -> None:
    aged = {**_entry(cards, key, "test"), "stop_requested_at": "2020-01-01T00:00:00+00:00"}
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, "test": aged}})


def mark(client, cards, key: str, stage: str = "test") -> dict:
    return stop(client, key, _entry(cards, key, stage), stage, mark_ended=True)


# ── the three points of the issue (current behaviour, kept without the mark) ──


@pytest.mark.parametrize("code", [404, 503])
def test_an_unconfirmed_stop_holds_the_stage_and_ignores_stuck(client, cards, upstream, code):
    key = _unconfirmed(client, cards, upstream, code)

    assert stop(client, key, _entry(cards, key, "test"), "test")["outcome"] == "stop_accepted"
    assert act(client, key, "test").json()["detail"]["reason"] == "stage_stopping"
    complete(client, "tfactory", "ev-stuck", status="stuck")
    assert _entry(cards, key, "test")["status"] == "stopping"


# ── the way out ──


def test_after_a_404_a_person_marks_the_test_stopped(client, cards, audit, upstream):
    key = _unconfirmed(client, cards, upstream, 404)

    answer = mark(client, cards, key)

    assert (answer["outcome"], answer["reason"]) == ("stopped", "upstream_not_running")
    assert answer["detail"] == "marked ended, not confirmed"
    entry = _entry(cards, key, "test")
    assert entry["status"] == "stopped" and entry["marked_ended"] is True
    assert "not confirmed by the factory" in entry["detail"]
    assert upstream.paths.count(STOP_PATH) == 2, "the stop is sent again first"
    (marked,) = (r for r in audit.list() if r.kind == "mark_card_stage_ended")
    assert marked.ok
    assert not any(r.ok for r in audit.list() if r.kind == "stop_card_stage")
    assert audit.verify() == []


def test_without_an_answer_the_mark_waits_and_then_applies(client, cards, upstream):
    key = _unconfirmed(client, cards, upstream, 503)

    early = mark(client, cards, key)
    assert early["outcome"] == "stop_accepted" and "15 minutes" in early["detail"]
    assert _entry(cards, key, "test")["status"] == "stopping"

    _relay_done(cards, key, "test")
    _age_first_stop(cards, key)
    assert mark(client, cards, key)["outcome"] == "stopped"


def test_a_stop_stored_before_the_change_counts_from_its_relay(client, cards, upstream):
    key = _unconfirmed(client, cards, upstream, 503)
    old = {k: v for k, v in _entry(cards, key, "test").items() if k != "stop_requested_at"}
    old["stop_relay_at"] = "2020-01-01T00:00:00+00:00"
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, "test": old}})

    assert mark(client, cards, key)["outcome"] == "stopped"


def test_a_run_the_factory_refuses_to_stop_is_never_marked(client, cards, upstream):
    key = _unconfirmed(client, cards, upstream, 503)
    upstream.overrides[STOP_PATH] = (409, {"detail": "a verify job runs"})
    _age_first_stop(cards, key)

    answer = mark(client, cards, key)

    assert (answer["outcome"], answer["detail"]) == ("refused", "a verify job runs")
    assert _entry(cards, key, "test")["status"] == "stopping"


def test_a_reachable_live_run_is_stopped_not_marked(client, cards, upstream):
    key = _unconfirmed(client, cards, upstream, 503)
    del upstream.overrides[STOP_PATH]

    assert mark(client, cards, key)["outcome"] == "stopped"
    assert "marked_ended" not in _entry(cards, key, "test")


def test_a_run_with_no_task_id_is_marked_after_the_wait(client, cards):
    """No stop can ever be sent, so only the wait and the warning apply (#702)."""
    key, entry = _test_dispatched(client, cards)
    bare = {k: v for k, v in entry.items() if k != "upstream_id"}
    cards.update(key, {"stage_runs": {**cards.get(key).stage_runs, "test": bare}})
    stop(client, key, bare, "test")
    _relay_done(cards, key, "test")
    _age_first_stop(cards, key)

    answer = mark(client, cards, key)

    assert (answer["outcome"], answer["reason"]) == ("stopped", "no_upstream_id")
    assert _entry(cards, key, "test")["marked_ended"] is True


def test_a_stop_that_was_not_sent_is_never_marked(client, cards, upstream, monkeypatch):
    key = _unconfirmed(client, cards, upstream, 503)
    _age_first_stop(cards, key)
    sent = upstream.paths.count(STOP_PATH)
    monkeypatch.setattr(card_intake, "_send_window_over", lambda _stamp: True)

    answer = mark(client, cards, key)

    assert (answer["outcome"], answer["reason"]) == ("stop_accepted", "upstream_unconfirmed")
    assert upstream.paths.count(STOP_PATH) == sent
    assert _entry(cards, key, "test")["status"] == "stopping"


@pytest.mark.parametrize(
    ("relay", "result"),
    [
        ({"status_code": 0, "ok": False, "steps": []}, "stopped"),  # attempted, silent
        ({"status_code": 0, "ok": False}, "stop_accepted"),  # refused before sending
    ],
)
def test_status_0_counts_only_for_an_attempted_request(  # noqa: PLR0913
    client, cards, upstream, monkeypatch, relay, result
):
    key = _unconfirmed(client, cards, upstream, 503)
    _age_first_stop(cards, key)
    monkeypatch.setattr(card_intake, "execute_action", lambda *_a, **_k: relay)

    assert mark(client, cards, key)["outcome"] == result


def test_a_code_run_is_not_marked_without_the_factory(client, cards, upstream):
    key, entry = _coded(client, cards)
    upstream.fail_at(STOP_PATH)
    stop(client, key, entry)
    _relay_done(cards, key)

    answer = mark(client, cards, key, "code")

    assert answer["outcome"] == "stop_accepted" and "only a test run" in answer["detail"]
    assert _entry(cards, key)["status"] == "stopping"


@pytest.mark.parametrize(("said", "result"), [("completed", "done"), ("failed", "failed")])
def test_a_late_done_counts_as_stopped_until_a_person_takes_it(  # noqa: PLR0913
    client, cards, audit, upstream, said, result
):
    key = _unconfirmed(client, cards, upstream, 404)
    complete(client, "tfactory", "ev-late", status=said)
    entry = _entry(cards, key, "test")
    assert (entry["status"], entry["ended"]) == ("stopped", said)
    assert cards.get(key).status == "blocked"
    sent = upstream.paths.count(STOP_PATH)

    assert stop(client, key, entry, "test")["reason"] == "already_terminal", "no flag, no take"
    assert mark(client, cards, key)["outcome"] == "ended"

    assert _entry(cards, key, "test")["status"] == result
    assert cards.get(key).status == ("done" if result == "done" else "blocked")
    assert upstream.paths.count(STOP_PATH) == sent, "nothing to stop"
    (stopped, taken) = sorted(audit.list(), key=lambda r: r.id)[-2:]
    assert (stopped.kind, stopped.ok) == ("stop_card_stage", False)
    assert (taken.kind, taken.ok, taken.status_code) == ("mark_card_stage_ended", True, 0)
    assert audit.verify() == []


def test_a_report_after_a_mark_is_kept_for_a_person_to_take(client, cards, upstream):
    key = _unconfirmed(client, cards, upstream, 404)
    mark(client, cards, key)

    complete(client, "tfactory", "ev-after-mark")

    entry = _entry(cards, key, "test")
    assert (entry["status"], entry["ended"]) == ("stopped", "completed")
    assert cards.get(key).status == "blocked"
    complete(client, "tfactory", "ev-again", status="failed")
    again = _entry(cards, key, "test")
    assert (again["ended"], again["revision"]) == ("completed", entry["revision"])
    _relay_done(cards, key, "test")
    assert mark(client, cards, key)["outcome"] == "ended"
    assert _entry(cards, key, "test")["status"] == "done"


def test_a_result_is_not_taken_while_the_stop_may_be_on_its_way(client, cards, upstream):
    key, entry = _test_dispatched(client, cards)
    upstream.fail_at(STOP_PATH, 404)
    stop(client, key, entry, "test")
    complete(client, "tfactory", "ev-quick")

    assert mark(client, cards, key)["reason"] == "stop_in_progress"
    assert _entry(cards, key, "test")["status"] == "stopped"


@pytest.mark.parametrize("code", [401, 500])
def test_an_error_answer_is_never_marked(client, cards, upstream, code):
    """The factory answered, and did not say the run ended: waiting changes nothing."""
    key = _unconfirmed(client, cards, upstream, code)
    _age_first_stop(cards, key)

    assert mark(client, cards, key)["outcome"] == "stop_accepted"
    assert _entry(cards, key, "test")["status"] == "stopping"


def test_taking_a_result_starts_no_queued_stage_but_run_does(client, cards, upstream):
    key = _card(client)["card_key"]
    act(client, key, "run")
    complete(client, "pfactory", "ev-plan")
    upstream.fail_at(STOP_PATH, 503)
    stop(client, key, _entry(cards, key))
    complete(client, "aifactory", "ev-code-late")
    _relay_done(cards, key)

    assert mark(client, cards, key, "code")["outcome"] == "ended"

    assert _entry(cards, key, "test")["status"] == "queued"
    assert cards.get(key).status == "in_progress"
    act(client, key, "test")
    assert _entry(cards, key, "test")["status"] == "dispatched"


@pytest.mark.parametrize("sent", ["true", 1])
def test_rest_refuses_a_mark_that_is_not_a_boolean(client, cards, upstream, sent):
    key = _unconfirmed(client, cards, upstream, 404)
    entry = _entry(cards, key, "test")
    body = {
        "stage": "test",
        "run_id": entry["run_id"],
        "expected_revision": entry["revision"],
        "repository_id": None,
        "mark_ended": sent,
    }

    assert client.post(f"/api/cards/{key}/actions/stop", json=body).status_code == 422
    assert _entry(cards, key, "test")["status"] == "stopping"


def test_the_mark_needs_a_stop_first_and_the_exact_run(client, cards, upstream):
    key, entry = _test_dispatched(client, cards)

    assert mark(client, cards, key)["reason"] == "not_stopping"
    stale = stop(client, key, entry, "test", mark_ended=True, run_id="other")
    assert stale["reason"] == "run_not_found"
    assert STOP_PATH not in upstream.paths


def test_an_alive_marked_run_does_not_get_a_second_beside_it(client, cards, upstream):
    """TFactory answers 409 while the old workspace is alive: the attempt fails."""
    key = _unconfirmed(client, cards, upstream, 404)
    mark(client, cards, key)
    _relay_done(cards, key, "test")
    upstream.fail_at(TEST_DOOR, 409)

    act(client, key, "test")

    assert _entry(cards, key, "test")["status"] == "failed"


def test_mcp_marks_with_the_same_rule(client, cards, upstream):
    key = _unconfirmed(client, cards, upstream, 404)
    entry = _entry(cards, key, "test")

    answer = call_mcp(
        client,
        "cfactory_stop_card_stage",
        {
            "card_key": key,
            "stage": "test",
            "run_id": entry["run_id"],
            "expected_revision": entry["revision"],
            "repository_id": None,
            "mark_ended": True,
        },
    )

    assert (answer["outcome"], answer["detail"]) == ("stopped", "marked ended, not confirmed")


@pytest.mark.parametrize("sent", ["true", 1, None])
def test_mcp_refuses_a_mark_that_is_not_a_boolean(client, cards, upstream, sent):
    key, entry = _test_dispatched(client, cards)
    arguments = {"card_key": key, **_identity(entry, "test"), "mark_ended": sent}

    answer = call_mcp(client, "cfactory_stop_card_stage", arguments)

    assert answer["reason"] == "invalid_mark_ended"
    assert STOP_PATH not in upstream.paths, "nothing is stopped"
    assert _entry(cards, key, "test") == entry


def test_a_confirmed_stop_does_not_answer_as_marked(client, cards, upstream):
    key, entry = _test_dispatched(client, cards)

    answer = stop(client, key, entry, "test", mark_ended=False)

    assert answer["outcome"] == "stopped" and "detail" not in answer
    assert upstream.paths.count(STOP_PATH) == 1


@pytest.mark.parametrize("first", [503, 409], ids=["retry_refused", "first_stop_refused"])
def test_a_refused_stop_restarts_the_15_minutes(client, cards, upstream, first):
    key, entry = _test_dispatched(client, cards)
    upstream.fail_at(STOP_PATH, first)
    stop(client, key, entry, "test")
    _relay_done(cards, key, "test")
    if first != 409:
        _age_first_stop(cards, key)
        upstream.fail_at(STOP_PATH, 409)
        assert mark(client, cards, key)["outcome"] == "refused"
        _relay_done(cards, key, "test")
    assert _entry(cards, key, "test")["stop_requested_at"] is None, "the 409 cleared it"
    upstream.fail_at(STOP_PATH, 503)
    if first == 409:
        stop(client, key, _entry(cards, key, "test"), "test")
        _relay_done(cards, key, "test")

    answer = mark(client, cards, key)

    assert answer["outcome"] == "stop_accepted" and "15 minutes" in answer["detail"]

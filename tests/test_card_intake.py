"""Card -> factory intake + PARR status write-back (RFC-0019 Phase 3, #302).

Contract points covered:

* promoting a card to ``ready`` with a tier dispatches ONCE and joins the card
  to a work item via ``correlation_key``;
* a second promotion of the joined card does NOT re-dispatch (idempotency —
  this is the guard the mutation check weakens);
* low/medium and hard take the DIFFERENT documented routes (AIFactory build vs
  PFactory planning first);
* an inbound PARR completion event moves the joined card's status;
* a dispatch failure is surfaced (card blocked + ``ok=False`` audit entry), not
  swallowed into a card that still looks ready — and never a 500.
"""

from __future__ import annotations

import pytest
from cards_harness import Upstream, build_client
from cfactory import card_intake, routes_events
from cfactory.audit import AuditStore
from cfactory.auth import reset_keystore
from cfactory.card_intake import card_status_for
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.models import ServiceState, WorkItem
from cfactory.store import WorkItemStore

# Not a credential: the HMAC anchor for the temp audit chain in these tests.
_TEST_HMAC = "card-intake-test-hmac"

AIF_INTAKE = card_intake.AIFACTORY_INTAKE_ENDPOINT
PF_INTAKE = card_intake.PFACTORY_INTAKE_ENDPOINT


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def items(tmp_path):
    return WorkItemStore(f"sqlite:///{tmp_path / 'items.db'}")


@pytest.fixture
def audit(tmp_path):
    return AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret=_TEST_HMAC)


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture
def client(cards, items, audit, upstream, monkeypatch):
    # An intake project is configured, so a low/medium card has a build target.
    settings = Settings(intake_project_id="proj-1")
    monkeypatch.setattr(card_intake, "get_settings", lambda: settings)
    return build_client(cards, items, audit, upstream)


@pytest.fixture(autouse=True)
def _restore_keystore():
    yield
    reset_keystore()


def _card(client, **overrides) -> dict:
    body = {"title": "Ship the widget", "acceptance_criteria": ["AC#1: it ships"]}
    body.update(overrides)
    resp = client.post("/api/cards", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _promote(client, card_key: str, tier: str = "low") -> dict:
    resp = client.patch(f"/api/cards/{card_key}", json={"status": "ready", "tier": tier})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_promoting_to_ready_dispatches_once_and_joins(client, upstream):
    """The headline contract: ready + tier -> one dispatch, card joined."""
    card = _card(client)
    assert card["correlation_key"] is None

    promoted = _promote(client, card["card_key"])

    assert len(upstream.calls) == 1
    assert upstream.calls[0][0] == AIF_INTAKE
    # Joined to the work item the dispatch created, and no longer merely "ready".
    assert promoted["correlation_key"] == "task-7"
    assert promoted["status"] == "in_progress"


def test_second_promotion_does_not_redispatch(client, upstream):
    """Idempotency: a joined card re-promoted is a no-op, not a second build."""
    card = _card(client)
    _promote(client, card["card_key"])
    assert len(upstream.calls) == 1

    again = client.patch(f"/api/cards/{card['card_key']}", json={"status": "ready"})

    assert again.status_code == 200
    assert len(upstream.calls) == 1, "re-promotion double-dispatched"
    assert again.json()["correlation_key"] == "task-7"


@pytest.mark.parametrize("tier", ["low", "medium"])
def test_small_card_goes_straight_to_aifactory_build(client, upstream, tier):
    """RFC-0011 §3: low/medium skip planning and build directly."""
    card = _card(client)
    _promote(client, card["card_key"], tier=tier)

    path, payload = upstream.calls[0]
    assert path == AIF_INTAKE
    assert payload["project_id"] == "proj-1"
    assert payload["payload"]["labels"] == [f"factory:{tier}"]


def test_hard_card_routes_through_pfactory_planning(client, upstream):
    """RFC-0011 §3: hard gets PFactory's full decomposition first."""
    card = _card(client)
    _promote(client, card["card_key"], tier="hard")

    path, payload = upstream.calls[0]
    assert path == PF_INTAKE
    assert payload["title"] == "Ship the widget"
    assert "AC#1: it ships" in payload["text"]


def test_ready_without_a_tier_does_not_dispatch(client, upstream):
    """RFC-0019 §3.2 gates intake on a tier; a triage-ready card just waits."""
    card = _card(client)
    resp = client.patch(f"/api/cards/{card['card_key']}", json={"status": "ready"})

    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"
    assert upstream.calls == []


def test_card_created_directly_as_ready_dispatches(client, upstream):
    """Intake keys off the card's state, not on which verb produced it."""
    card = _card(client, status="ready", tier="medium")

    assert len(upstream.calls) == 1
    assert card["correlation_key"] == "task-7"


def test_inbound_parr_event_updates_the_joined_card(client, cards, upstream):
    """The board is the live view: the same event stream drives the card."""
    card = _card(client)
    _promote(client, card["card_key"])

    running = client.post(
        "/api/events",
        json={
            "id": "ev-1",
            "correlation_key": "task-7",
            "service": "aifactory",
            "task_id": "task-7",
            "status": "in_progress",
        },
    )
    assert running.status_code == 200
    assert cards.get(card["card_key"]).status == "in_progress"

    done = client.post(
        "/api/events",
        json={
            "id": "ev-2",
            "correlation_key": "task-7",
            "service": "aifactory",
            "task_id": "task-7",
            "status": "completed",
        },
    )
    assert done.status_code == 200
    assert cards.get(card["card_key"]).status == "done"


def test_inbound_failure_event_blocks_the_joined_card(client, cards):
    card = _card(client)
    _promote(client, card["card_key"])

    client.post(
        "/api/events",
        json={
            "id": "ev-1",
            "correlation_key": "task-7",
            "service": "aifactory",
            "task_id": "task-7",
            "status": "failed",
        },
    )

    assert cards.get(card["card_key"]).status == "blocked"


def test_a_late_older_tfactory_result_does_not_move_the_card(client, cards):
    """TFactory#1718 O5."""
    card = _card(client)
    _promote(client, card["card_key"])

    def post(event_id, status, time):
        event = {"id": event_id, "correlation_key": "task-7", "service": "tfactory"}
        event |= {"task_id": "spec-1", "status": status, "time": time}
        assert client.post("/api/events", json=event).status_code == 200
        return cards.get(card["card_key"]).status

    newer = post("attempt-2", "triaged", "2026-06-04T16:00:00Z")
    assert post("attempt-1", "triage_failed", "2026-06-04T15:00:00Z") == newer


def test_an_older_card_write_that_lands_last_is_redone(client, cards, monkeypatch):
    """TFactory#1718: two ordinary deliveries, the second handled inside the first."""
    card = _card(client)
    _promote(client, card["card_key"])
    real, raced = routes_events.apply_status, []

    def post(event_id, status, time):
        event = {"id": event_id, "correlation_key": "task-7", "service": "tfactory"}
        event |= {"task_id": "spec-1", "status": status, "time": time}
        assert client.post("/api/events", json=event).status_code == 200

    def overtaken(*args, **kwargs):
        if not raced:
            raced.append(True)
            post("attempt-2", "triaged", "2026-06-04T16:00:00Z")
        return real(*args, **kwargs)

    monkeypatch.setattr(routes_events, "apply_status", overtaken)
    post("attempt-1", "triage_failed", "2026-06-04T15:00:00Z")

    # "triaged" with the code stage still owed; the older verdict would be "blocked".
    assert cards.get(card["card_key"]).status == "in_progress"


def test_event_for_an_unjoined_correlation_touches_no_card(client, cards):
    """An ordinary GitHub-issue run must not disturb the board."""
    card = _card(client)

    client.post(
        "/api/events",
        json={
            "id": "ev-1",
            "correlation_key": "issue-99",
            "service": "aifactory",
            "task_id": "t-99",
            "status": "failed",
        },
    )

    assert cards.get(card["card_key"]).status == "backlog"


def test_dispatch_failure_is_surfaced_not_swallowed(client, cards, audit, upstream):
    """A failed dispatch blocks the card and audits ok=False — never a silent
    'ready' and never a 500 back at the caller."""
    upstream.status_code = 500
    upstream.body = {"error": "boom"}
    card = _card(client)

    resp = client.patch(f"/api/cards/{card['card_key']}", json={"status": "ready", "tier": "low"})

    assert resp.status_code == 200, "a dispatch failure must not 500 the request"
    assert resp.json()["status"] == "blocked"
    assert resp.json()["correlation_key"] is None
    dispatches = [e for e in audit.list() if e.kind == "dispatch_card"]
    assert len(dispatches) == 1
    assert dispatches[0].ok is False
    assert dispatches[0].status_code == 500
    # Blocked, not joined — so a retry after the upstream recovers still works.
    assert cards.get(card["card_key"]).correlation_key is None


def test_unconfigured_intake_project_blocks_instead_of_pretending(
    cards, items, audit, upstream, monkeypatch
):
    """No CFACTORY_INTAKE_PROJECT_ID: a low/medium card cannot be built, so it is
    blocked with that reason rather than left looking dispatched."""
    monkeypatch.setattr(card_intake, "get_settings", lambda: Settings(intake_project_id=None))
    client = build_client(cards, items, audit, upstream)

    card = _card(client)
    resp = client.patch(f"/api/cards/{card['card_key']}", json={"status": "ready", "tier": "low"})

    assert resp.status_code == 200
    assert resp.json()["status"] == "blocked"
    assert upstream.calls == []


def _item(**stages) -> WorkItem:
    return WorkItem(
        correlation_key="k",
        **{svc: ServiceState(task_id="t", status=status) for svc, status in stages.items()},
    )


def test_a_finished_plan_is_not_a_finished_card():
    """PFactory 'done' means the BUILD is next — mapping it to `done` would lie
    on the board and then flip back."""
    assert card_status_for(_item(pfactory="completed")) == "in_progress"
    assert card_status_for(_item(pfactory="completed", aifactory="in_progress")) == "in_progress"
    assert card_status_for(_item(pfactory="completed", aifactory="completed")) == "done"
    # The verdict stage wins over an earlier green one.
    assert card_status_for(_item(aifactory="completed", tfactory="failed")) == "blocked"
    # No stage state at all yet -> nothing honest to say.
    assert card_status_for(WorkItem(correlation_key="k")) is None


# ── #434: the card BODY must reach the producers, not just its criteria ───────
#
# _brief renders the card for all three intake doors. It used to emit title plus
# acceptance criteria and nothing else, so the planner, the coder and the
# verifier all worked from the criteria alone and never saw the description.
#
# Measured on FCT-4: a 2004-byte card describing a Goal, What to build (naming
# the exact functions to export), Acceptance Criteria and Out of scope reached
# the coder as 1000 bytes of acceptance criteria. AIFactory#1421 recorded the
# result as the coder "paraphrasing an enumerated API" -- 0/4 names at low tier,
# 1/4 at medium. It was never told; a better model just guessed better names.


class _Card:
    """The three fields _brief reads. Not the ORM Card: this exercises the
    rendering, and a real Card would need a store, a tenant and a status."""

    def __init__(self, title="T", description=None, acceptance_criteria=()):
        self.title = title
        self.description = description
        self.acceptance_criteria = list(acceptance_criteria)


def test_the_body_reaches_the_producer() -> None:
    """The headline: what the card says must survive the trip."""
    brief = card_intake._brief(
        _Card(
            title="Tic tac toe",
            description=(
                "## What to build\n\n"
                "- `emptyBoard()` a fresh board\n"
                "- `winner(board)` X, O or null\n"
            ),
            acceptance_criteria=["playable in a browser"],
        )
    )

    assert "emptyBoard" in brief
    assert "winner(board)" in brief
    assert "playable in a browser" in brief


def test_criteria_are_appended_not_substituted() -> None:
    """The bug was substitution. Both must be present when the body has no
    criteria section of its own."""
    brief = card_intake._brief(
        _Card(description="## Goal\n\nSomething useful.\n", acceptance_criteria=["AC one"])
    )

    assert "Something useful." in brief
    assert "## Acceptance Criteria" in brief
    assert "- AC one" in brief


def test_the_criteria_section_is_not_emitted_twice() -> None:
    """The description IS the issue body, and the tracked criteria were parsed
    out of its own Acceptance Criteria section. Appending them again puts two
    lists in one prompt, and a reader has to decide which governs."""
    brief = card_intake._brief(
        _Card(
            description="## Acceptance Criteria\n\n- it ships\n",
            acceptance_criteria=["it ships"],
        )
    )

    assert brief.lower().count("## acceptance criteria") == 1


def test_a_body_with_its_own_heading_does_not_gain_another() -> None:
    """AIFactory's from-issue prepends `# {title}` to whatever it receives. A
    heading here as well is how the title arrived three times over."""
    brief = card_intake._brief(
        _Card(title="Tic tac toe", description="# Tic tac toe\n\nBody text.\n")
    )

    assert brief.count("# Tic tac toe") == 1
    assert brief.startswith("# Tic tac toe")


def test_a_body_without_a_heading_gets_the_title() -> None:
    brief = card_intake._brief(_Card(title="Ship it", description="Just prose.\n"))

    assert brief.startswith("# Ship it")
    assert "Just prose." in brief


def test_a_card_with_neither_body_nor_criteria_still_says_what_it_is() -> None:
    """An empty brief would dispatch a build with no instructions at all."""
    assert card_intake._brief(_Card(title="Bare card")) == "# Bare card"


def test_criteria_only_still_works() -> None:
    """The pre-#434 shape must keep working: plenty of cards have no body."""
    brief = card_intake._brief(_Card(title="Ship it", acceptance_criteria=["AC one"]))

    assert brief.startswith("# Ship it")
    assert "- AC one" in brief


def test_aifactory_upstream_key_is_project_scoped():
    # #1972: the same spec id in two projects must not share a card key.
    from cfactory.card_intake import _upstream_key

    a = _upstream_key({"task_id": "p1:003-x", "spec_id": "003-x"}, "aifactory")
    b = _upstream_key({"task_id": "p2:003-x", "spec_id": "003-x"}, "aifactory")
    assert (a, b) == ("af-p1:003-x", "af-p2:003-x")
    assert _upstream_key({"spec_id": "003-x"}, "aifactory") is None
    long_id = "p:" + "x" * 130
    assert _upstream_key({"task_id": long_id, "spec_id": "x"}, "aifactory") is None


def test_overlong_aifactory_task_id_gives_no_key_and_a_safe_log(caplog):
    from cfactory.card_intake import _upstream_key

    task_id = "p:" + "x\n" * 70
    with caplog.at_level("WARNING"):
        key = _upstream_key({"task_id": task_id, "spec_id": "s"}, "aifactory")
    assert key is None
    assert "too long" in caplog.text
    msg = caplog.records[0].getMessage()
    assert "\n" not in msg  # no forged log lines
    assert "'" not in msg  # sanitize_log, not a repr

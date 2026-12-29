"""#704: PFactory's own event settles the plan stage of the card that sent the session."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from cfactory import api_deps, card_intake, card_ops, upstream_ws
from cfactory.adapters.pfactory import PFactoryAdapter
from cfactory.cards import CardCreate
from cfactory.config import get_settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from cfactory.models import CompletionEvent, Service, WorkItem
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    items,
    upstream,
)


def _session(upstream, sid):
    """PFactory's intake answers its session; the key is still unset then."""
    upstream.canned = False
    upstream.body = {"session_id": sid, "correlation_key": None, "status": "ingested"}


def _envelope(sid, status="emitted", phase="emit", key=None):
    """What PFactory's ``build_completion_event`` sends: no ``id``, no project."""
    return {
        "correlation_key": key or f"pf-{sid}",
        "service": "pfactory",
        "task_id": sid,
        "status": status,
        "phase": phase,
        "updated_at": datetime.now(UTC).isoformat(),
    }


def _send(client, sid, **kwargs):
    resp = client.post("/api/events", json=_envelope(sid, **kwargs))
    assert resp.status_code == 200, resp.text


def _running(client, upstream) -> str:
    _session(upstream, "001-a")
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    upstream.canned, upstream.body = False, {"task_id": "task-7"}
    return key


@pytest.mark.parametrize("event_key", [None, "owner/repo#7"])
def test_the_plans_own_event_settles_and_advances(client, cards, upstream, event_key):
    key = _running(client, upstream)

    _send(client, "001-a", key=event_key)
    _send(client, "001-a", key=event_key)

    assert _entry(cards, key, "plan")["status"] == "done"
    assert _entry(cards, key, "code")["status"] == "dispatched"
    assert len(upstream.calls) == 2


@pytest.mark.parametrize(
    ("status", "phase", "plan", "code"),
    [
        ("emitted", "worker_progress", "dispatched", "queued"),
        ("failed", "review", "failed", None),
        ("emitted", "emit", "done", "dispatched"),
    ],
)
def test_only_a_real_end_advances_while_the_plan_is_revised(  # noqa: PLR0913 — fixtures
    client, cards, upstream, status, phase, plan, code
):
    key = _running(client, upstream)
    entry = _entry(cards, key, "plan")
    _, held = card_intake.reserve_revise(
        cards,
        cards.get(key),
        run_id=entry["run_id"],
        expected_revision=entry["revision"],
        repository_id=entry.get("repository_id"),
    )

    _send(client, "001-a", status=status, phase=phase)
    card_intake.release_revise(cards, key, held["revising"]["id"])

    after = _entry(cards, key, "plan")
    assert (after["status"], "revising" in after) == (plan, False)
    if code:
        assert _entry(cards, key, "code")["status"] == code
    assert len(upstream.calls) == (2 if plan == "done" else 1)


@pytest.mark.parametrize("status", ["rejected", "failed"])
def test_an_ended_plan_without_a_build_blocks_the_card(client, cards, upstream, status):
    key = _running(client, upstream)

    _send(client, "001-a", status=status, phase="review")

    assert _entry(cards, key, "plan")["status"] == "failed"
    assert cards.get(key).status == "blocked"
    assert len(upstream.calls) == 1


def test_an_earlier_sessions_event_settles_nothing(client, cards, upstream):
    _session(upstream, "001-a")
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "plan")
    _send(client, "001-a", status="rejected", phase="review")
    _session(upstream, "002-a")
    act(client, key, "plan")

    _send(client, "001-a")
    assert _entry(cards, key, "plan")["status"] == "dispatched"

    _send(client, "002-a")
    assert _entry(cards, key, "plan")["status"] == "done"


@pytest.mark.parametrize(
    ("sid", "status", "phase"),
    [
        ("999-unknown", "emitted", "emit"),
        ("001-a", "emitted", "worker"),
        ("001-a", "emitted", "worker_progress"),
        ("001-a", "processed", "processed"),
    ],
)
def test_other_events_settle_nothing(client, cards, upstream, sid, status, phase):  # noqa: PLR0913
    key = _running(client, upstream)

    _send(client, sid, status=status, phase=phase)

    assert _entry(cards, key, "plan")["status"] == "dispatched"
    assert len(upstream.calls) == 1


@pytest.mark.parametrize("event_first", [True, False])
def test_an_event_and_the_poll_give_one_result(  # noqa: PLR0913 — fixtures
    client, cards, audit, upstream, monkeypatch, event_first
):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))
    key = _running(client, upstream)
    listing = PFactoryAdapter("http://upstream.invalid")
    listing._get_json = lambda _path: [{"session_id": "001-a", "status": "emitted"}]

    def poll():
        card_ops.settle_polled(
            cards, audit, listing.list_items(), endpoint="poll", transport=upstream.transport()
        )

    steps = [lambda: _send(client, "001-a"), poll]
    for step in steps if event_first else steps[::-1]:
        step()
        # The first of the two already settles it, whichever it is.
        assert _entry(cards, key, "plan")["status"] == "done"

    assert _entry(cards, key, "plan")["status"] == "done"
    assert _entry(cards, key, "code")["status"] == "dispatched"
    assert len(upstream.calls) == 2


def _dispatched(store, card_key, status="dispatched"):
    store.create(CardCreate(title="t", card_key=card_key))
    entry = {
        "service": "pfactory",
        "status": status,
        "run_id": f"r-{card_key}",
        "dispatched_at": datetime.now(UTC).isoformat(),
        "upstream_id": "001-a",
    }
    store.update_stage_runs(card_key, lambda _runs: ({"plan": entry}, {}))


def _apply(store, status="emitted"):
    event = CompletionEvent(**_envelope("001-a", status=status))
    card_intake.apply_status(store, WorkItem(correlation_key="pf-001-a"), event=event)


def _plan(store, key):
    return store.get(key).stage_runs["plan"]["status"]


def test_an_event_never_settles_another_tenants_card(cards):
    other = cards.scoped("b")
    _dispatched(other, "FCT-9")

    _apply(cards.scoped("a"))
    assert _plan(other, "FCT-9") == "dispatched"

    _apply(other)
    assert _plan(other, "FCT-9") == "done"


def test_a_session_two_cards_claim_settles_neither(cards):
    _dispatched(cards, "FCT-1")
    _dispatched(cards, "FCT-2")

    _apply(cards)

    assert [_plan(cards, k) for k in ("FCT-1", "FCT-2")] == ["dispatched", "dispatched"]


def test_a_discard_event_ends_a_stopping_plan(cards):
    _dispatched(cards, "FCT-1", status="stopping")

    _apply(cards, status="discarded")

    assert _plan(cards, "FCT-1") == "stopped"
    assert cards.get("FCT-1").status == "blocked"


def test_another_services_event_settles_nothing(cards):
    _dispatched(cards, "FCT-1")
    event = CompletionEvent(**{**_envelope("001-a"), "service": "aifactory"})

    card_intake.apply_status(cards, WorkItem(correlation_key="pf-001-a"), event=event)

    assert _plan(cards, "FCT-1") == "dispatched"


@pytest.mark.parametrize("field", ["listed_id", "ref"])
def test_an_older_attempt_settles_on_the_id_it_holds(cards, field):
    _dispatched(cards, "FCT-1")
    entry = dict(cards.get("FCT-1").stage_runs["plan"])
    entry[field] = entry.pop("upstream_id")
    cards.update_stage_runs("FCT-1", lambda _runs: ({"plan": entry}, {}))

    _apply(cards)

    assert _plan(cards, "FCT-1") == "done"


def test_a_deleted_claimant_still_claims_the_session(cards):
    _dispatched(cards, "FCT-1")
    _dispatched(cards, "FCT-2")
    cards.delete("FCT-2")

    _apply(cards)

    assert _plan(cards, "FCT-1") == "dispatched"

    # Alone, the deleted one is still not written.
    cards.delete("FCT-1")
    _apply(cards)

    deleted = cards.list_by_stage_run("plan", "001-a")
    assert [c.stage_runs["plan"]["status"] for c in deleted] == ["dispatched", "dispatched"]


def _join(store, card_key, key="owner/repo#7", session="001-a", status="dispatched"):
    """A card joined on ``key`` whose plan attempt sent ``session``.

    Its dispatch ref is the key, so with one repository it sees the whole work item.
    """
    _dispatched(store, card_key, status)

    def mutate(runs):
        plan = {**runs["plan"], "upstream_id": session, "ref": key}
        return {"plan": plan}, {"correlation_key": key}

    store.update_stage_runs(card_key, mutate)


def _one_repository(store):
    """A one-repository deployment: a card then reads its key's work item unfiltered."""
    connection = store.create_connection(
        GitConnectionCreate(provider="github", base_url="https://one.test")
    )
    store.create_repository(connection.id, GitRepositoryCreate(project="owner/repo"))


def _deliver(store, sid="001-a", key="owner/repo#7", **kwargs):
    event = CompletionEvent(**_envelope(sid, key=key, **kwargs))
    state = {"task_id": sid, "status": event.status}
    item = WorkItem(correlation_key=key, pfactory=state, timeline=[event])
    card_intake.apply_status(store, item, event=event)
    return item


def _later_build_event(store, item):
    """An AIFactory event on the same work item, which still holds that PFactory slice."""
    body = _envelope("t-1", key=item.correlation_key)
    event = CompletionEvent(**{**body, "service": "aifactory"})
    item = item.model_copy(update={"timeline": [*item.timeline, event]})
    card_intake.apply_status(store, item, event=event)


@pytest.mark.parametrize("holder", ["live", "settled", "deleted", "two"])
def test_a_held_session_never_reaches_the_key_lookup(cards, holder):
    _one_repository(cards)
    _join(cards, "FCT-B", session="009-b")
    _dispatched(cards, "FCT-A", status="done" if holder == "settled" else "dispatched")
    if holder == "deleted":
        cards.delete("FCT-A")
    if holder == "two":
        _dispatched(cards, "FCT-C")

    item = _deliver(cards)
    assert _plan(cards, "FCT-B") == "dispatched"
    if holder == "live":
        assert _plan(cards, "FCT-A") == "done"

    _later_build_event(cards, item)
    assert _plan(cards, "FCT-B") == "dispatched"


@pytest.mark.parametrize("holder", ["live", "deleted", "two"])
def test_a_held_sessions_progress_event_leaves_the_cards_alone(cards, holder):
    _one_repository(cards)
    _join(cards, "FCT-B", session="009-b")
    _dispatched(cards, "FCT-A")
    if holder == "deleted":
        cards.delete("FCT-A")
    if holder == "two":
        _dispatched(cards, "FCT-C")
    before = [cards.get(k, include_deleted=True) for k in ("FCT-A", "FCT-B")]

    _deliver(cards, status="processed", phase="processed")

    assert [cards.get(k, include_deleted=True) for k in ("FCT-A", "FCT-B")] == before


def test_the_holder_on_the_events_key_keeps_its_status_write_back(cards):
    _join(cards, "FCT-A")
    before = cards.get("FCT-A").status

    _deliver(cards, status="processed", phase="processed")

    assert cards.get("FCT-A").status != before


@pytest.mark.parametrize("session", ["009-b", "001-a"])
def test_the_session_picks_among_cards_on_one_key(cards, session):
    _join(cards, "FCT-B", session="009-b")
    _join(cards, "FCT-A", session="001-a")
    mine, other = ("FCT-B", "FCT-A") if session == "009-b" else ("FCT-A", "FCT-B")

    _deliver(cards, session)

    assert (_plan(cards, mine), _plan(cards, other)) == ("done", "dispatched")


def test_a_deleted_card_on_the_events_key_is_not_written(cards):
    _join(cards, "FCT-A")
    cards.delete("FCT-A")

    _deliver(cards)

    [deleted] = cards.list_by_stage_run("plan", "001-a")
    assert deleted.stage_runs["plan"]["status"] == "dispatched"


def test_a_session_no_card_holds_settles_no_other_attempt(cards):
    _one_repository(cards)
    _join(cards, "FCT-B", session="009-b")

    item = _deliver(cards, "999-x")
    _later_build_event(cards, item)
    assert _plan(cards, "FCT-B") == "dispatched"

    _deliver(cards, "009-b")
    assert _plan(cards, "FCT-B") == "done"


def _only(store, card_key, field):
    """Keep the attempt's session under ``field`` alone, or under nothing."""

    def mutate(runs):
        entry = dict(runs["plan"])
        sid = entry.pop("upstream_id")
        return {"plan": {**entry, **({field: sid} if field else {})}}, {}

    store.update_stage_runs(card_key, mutate)


def test_a_foreign_session_leaves_an_attempt_known_by_its_listed_id(cards):
    _one_repository(cards)
    _join(cards, "FCT-B", session="009-b")
    _only(cards, "FCT-B", "listed_id")

    _deliver(cards, "999-x")

    assert _plan(cards, "FCT-B") == "dispatched"


def test_an_attempt_with_no_session_id_is_not_judged_by_session(cards):
    _join(cards, "FCT-B")
    _only(cards, "FCT-B", None)
    item = WorkItem(correlation_key="owner/repo#7", pfactory={"task_id": "x", "status": "emitted"})

    card_intake._settle(cards, cards.get("FCT-B"), item)

    assert _plan(cards, "FCT-B") == "done"


def test_an_item_with_no_plan_slice_changes_nothing(cards):
    _join(cards, "FCT-B")
    before = cards.get("FCT-B")

    card_intake.apply_status(cards, WorkItem(correlation_key="owner/repo#7"))

    assert cards.get("FCT-B") == before


@pytest.mark.parametrize("status", ["emitted", "discarded"])
def test_a_late_event_leaves_a_stopped_plan(cards, status):
    _dispatched(cards, "FCT-1", status="stopped")
    before = cards.get("FCT-1")

    _apply(cards, status=status)

    assert cards.get("FCT-1") == before


def test_the_events_route_never_settles_another_tenants_card(client, cards, items, monkeypatch):
    monkeypatch.setattr(get_settings(), "multi_tenant", True)
    # The real tenant scoping of the route, not the harness's unscoped override.
    for dep in (api_deps.cards_store_dep, api_deps.store_dep):
        client.app.dependency_overrides.pop(dep)
    monkeypatch.setattr(api_deps, "get_cards_store", lambda: cards)
    monkeypatch.setattr(api_deps, "get_store", lambda: items)
    other = cards.scoped("b")
    _dispatched(other, "FCT-9")

    def post(tenant, key=None):
        body = _envelope("001-a", key=key)
        resp = client.post("/api/events", json=body, headers={"X-Tenant-Id": tenant})
        assert resp.status_code == 200, resp.text

    post("a")
    assert _plan(other, "FCT-9") == "dispatched"

    post("b", "owner/repo#7")
    assert _plan(other, "FCT-9") == "done"


def test_the_relay_socket_never_settles_another_tenants_card(cards, items, audit, monkeypatch):
    monkeypatch.setattr(get_settings(), "multi_tenant", True)
    monkeypatch.setattr(upstream_ws, "get_cards_store", lambda: cards)
    monkeypatch.setattr(upstream_ws, "get_audit_store", lambda: audit)
    other = cards.scoped("b")
    _dispatched(other, "FCT-9")

    def relay(tenant, key=None):
        raw = json.dumps(_envelope("001-a", key=key))
        coro = upstream_ws.handle_message(Service.PFACTORY, raw, items, AsyncMock(), tenant)
        asyncio.run(coro)

    relay(None)
    assert _plan(other, "FCT-9") == "dispatched"

    # Work item keys are unique across tenants, so the second uses the other key.
    relay("b", "owner/repo#7")
    assert _plan(other, "FCT-9") == "done"

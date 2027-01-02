"""#673: a final result seen only by polling finishes the card's stage."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import product

import pytest
from cards_harness import Upstream
from cfactory import card_intake, card_ops, progress
from cfactory.adapters.aifactory import AIFactoryAdapter
from cfactory.adapters.base import AdapterError, AdapterItem
from cfactory.adapters.pfactory import PFactoryAdapter
from cfactory.adapters.tfactory import TFactoryAdapter
from cfactory.api_deps import adapters_dep
from cfactory.cards import CardCreate
from cfactory.config import Settings
from cfactory.models import Service, ServiceState, Stage, WorkItem
from cfactory.status_taxonomy import TESTS_REJECTED
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _coded,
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

TF_PROJECT = "tf-p"


@pytest.fixture
def upstream():
    """TFactory's intake names its own project (#672); the other doors ignore it."""
    return Upstream(body={"task_id": "task-7", "workspace_project_id": TF_PROJECT})


@pytest.fixture(autouse=True)
def _no_grace(monkeypatch):
    """Most tests are about what settles, not when: the first sighting counts."""
    if hasattr(card_intake, "_POLL_GRACE"):
        monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(0))


@pytest.fixture
def poll(cards, items, audit, upstream):
    """One poll pass over the given listings, as the poll loop settles it."""

    def run(*adapters):
        for adapter in adapters:
            card_ops.settle_polled(
                cards,
                audit,
                adapter.list_items(),
                endpoint="progress-poll",
                transport=upstream.transport(),
                rejected=partial(progress._record_rejects, items, adapter.rejected_tests)
                if hasattr(adapter, "rejected_tests")
                else None,
            )

    return run


def _later() -> str:
    return (datetime.now(UTC) + timedelta(minutes=1)).isoformat()


def _listing(cls, **row):
    """A real adapter whose list is one row, so its normalising is under test."""
    adapter = cls("http://upstream.invalid")
    adapter._get_json = lambda _path: [{"correlation_key": "task-7", **row}]
    adapter._get_detail = lambda _path: None  # no task detail unless a test gives one
    return adapter


def _tf(status="completed", at=None, project=TF_PROJECT):
    return _listing(
        TFactoryAdapter,
        spec_id="task-7",
        project_id=project,
        status=status,
        updated_at=at or _later(),
    )


def _testing(client, cards) -> str:
    """A card whose test stage is dispatched and whose event is lost."""
    key, _ = _coded(client, cards)
    complete(client, "aifactory", "ev-code")
    act(client, key, "test")
    return key


def _state(cards, key, stage="test"):
    return _entry(cards, key, stage)["status"], cards.get(key).status


def test_a_polled_result_finishes_the_stage(client, cards, poll):
    key = _testing(client, cards)

    poll(_tf())

    assert _state(cards, key) == ("done", "done")


def test_the_poll_loop_settles(client, cards, items, audit, monkeypatch):
    key = _testing(client, cards)

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(progress, "build_adapters", lambda _s: [_tf("failed")])
    monkeypatch.setattr(progress, "get_store", lambda: items)
    monkeypatch.setattr(progress, "get_cards_store", lambda: cards)
    monkeypatch.setattr(progress, "get_audit_store", lambda: audit)
    monkeypatch.setattr(progress.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(progress._poll_loop(progress.LiveProgressHub(), _Manager(), None, 0))

    assert _state(cards, key) == ("failed", "blocked")


class _Manager:
    async def broadcast(self, *_a, **_k):
        pass

    async def broadcast_snapshot(self, *_a, **_k):
        pass


@pytest.mark.parametrize("status", ["stuck", "stalled", "generating"])
def test_a_result_that_is_not_final_changes_nothing(client, cards, status, poll):
    key = _testing(client, cards)

    poll(_tf(status))

    assert _state(cards, key) == ("dispatched", "in_progress")


def test_a_result_from_an_earlier_run_is_ignored(client, cards, poll):
    key = _testing(client, cards)

    poll(_tf(at="2026-01-01T00:00:00+00:00"))

    assert _state(cards, key) == ("dispatched", "in_progress")


def test_a_card_with_nothing_in_flight_is_left_alone(client, cards, poll):
    key = _testing(client, cards)
    complete(client, "tfactory", "ev-test")
    cards.update(key, {"status": "ready"})

    poll(_tf("failed"))

    assert _state(cards, key) == ("done", "ready")


def _running(client) -> str:
    """A ``run`` card: plan dispatched, code and test queued."""
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    return key


def _af(status, reason=None, at=None):
    return _listing(
        AIFactoryAdapter,
        id="task-7",
        status=status,
        reviewReason=reason,
        updated_at=at or _later(),
    )


def _planned(status="emitted", board_state="done", **row):
    return _listing(
        PFactoryAdapter, session_id="task-7", status=status, board_state=board_state, **row
    )


def test_a_polled_result_dispatches_the_next_stage_once(client, cards, upstream, poll):
    key = _running(client)

    poll(_planned())
    assert _entry(cards, key, "code")["status"] == "dispatched"
    complete(client, "pfactory", "ev-late")
    poll(_planned())

    assert _entry(cards, key, "plan")["status"] == "done"
    assert _entry(cards, key, "code")["status"] == "dispatched"
    assert len(upstream.calls) == 2


def test_an_approval_starts_the_build_at_once(client, cards, upstream, poll, monkeypatch):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(minutes=10))
    key = _running(client)

    for _ in range(2):
        poll(_planned("approved"))

    assert _entry(cards, key, "plan")["status"] == "done"
    assert _entry(cards, key, "code")["status"] == "dispatched"
    assert len(upstream.calls) == 2


def test_a_plan_says_what_it_waits_for(client, cards, upstream, poll):
    key = _running(client)
    revision = _entry(cards, key, "plan").get("revision")

    def detail(status, column, **row):
        poll(_planned(status, column, **row))
        return _entry(cards, key, "plan").get("detail")

    assert detail("processing", "in_progress") is None
    assert detail("processed", "human_review", gates_passed=True) == "waits for you: read and approve the plan"
    assert "found problems" in detail("processed", "human_review", gates_passed=False)
    assert detail("processing", "in_progress") is None
    entry = _entry(cards, key, "plan")
    assert (entry["status"], entry.get("revision")) == ("dispatched", revision)
    assert len(upstream.calls) == 1


@pytest.mark.parametrize("detail", [None, "the agent was not honoured"])
def test_a_build_says_that_it_waits_for_an_answer(client, cards, upstream, poll, detail):
    key, _ = _coded(client, cards)
    cards.update_stage_runs(key, lambda r: ({**r, "code": {**r["code"], "detail": detail}}, {}))
    before, calls = _entry(cards, key, "code"), len(upstream.calls)

    def waits_for(*row, **at):
        poll(_af(*row, **at))
        entry = _entry(cards, key, "code")
        assert {**entry, "waits_for": None} == {**before, "waits_for": None}
        return entry.get("waits_for")

    asks = ("human_review", "needs_input")
    old = "2026-01-01T00:00:00+00:00"  # a row from before this attempt says nothing
    assert waits_for(*asks, at=old) is None
    for _ in range(2):
        assert waits_for(*asks) == "waits for you: answer the coder's question in AIFactory"
    assert waits_for("in_progress", at=old)
    assert waits_for("in_progress", "needs_input") is None  # it goes on; the reason may lag
    assert waits_for(*asks)
    assert len(upstream.calls) == calls

    poll(_af("human_review", "completed"))
    entry = _entry(cards, key, "code")
    assert (entry["status"], entry["waits_for"]) == ("done", None)


def test_aifactory_lists_a_finished_build_for_review(client, cards, poll):
    key, _ = _coded(client, cards)

    poll(
        _listing(
            AIFactoryAdapter,
            id="task-7",
            status="human_review",
            reviewReason="completed",
            updated_at=_later(),
        ),
    )

    assert _entry(cards, key, "code")["status"] == "done"


def test_an_attempt_from_before_the_deploy_settles_without_dispatching(
    client, cards, upstream, poll
):
    key = _running(client)

    def old(runs):
        del runs["plan"]["listed_id"]
        return runs, {}

    cards.update_stage_runs(key, old)

    poll(_planned())

    assert _entry(cards, key, "plan")["status"] == "done"
    assert _entry(cards, key, "code")["status"] == "queued"
    assert len(upstream.calls) == 1


def test_two_advances_from_one_read_send_one_stage(client, cards, upstream):
    key = _running(client)

    def done(runs):
        runs["plan"]["status"] = "done"
        return runs, {}

    seen = cards.update_stage_runs(key, done)
    for _ in range(2):
        card_intake._advance(
            cards, seen, settings=None, transport=upstream.transport(), on_dispatch=None
        )

    assert card_intake.stage_status(cards.get(key), Stage.CODE) == "dispatched"
    assert len(upstream.calls) == 2


# ── only the poll loop settles ───────────────────────────────────────────────


def test_refresh_does_not_settle(client, cards):
    """A read key may call refresh, so it must not finish or dispatch anything."""
    key = _testing(client, cards)
    client.app.dependency_overrides[adapters_dep] = lambda: [_tf()]

    assert client.post("/api/refresh").status_code == 200

    assert _state(cards, key) == ("dispatched", "in_progress")


# ── the wait ─────────────────────────────────────────────────────────────────


def _age_sighting(cards, key, stage="test"):
    def mutate(runs):
        since = datetime.now(UTC) - card_intake._POLL_GRACE
        runs[stage]["polled"]["since"] = since.isoformat()
        return runs, {}

    cards.update_stage_runs(key, mutate)


def test_a_result_settles_only_after_it_has_stood(client, cards, poll, monkeypatch):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(minutes=10))
    key = _testing(client, cards)
    revision = _entry(cards, key, "test")["revision"]

    poll(_tf())
    poll(_tf())
    assert _state(cards, key) == ("dispatched", "in_progress")
    assert _entry(cards, key, "test")["revision"] == revision  # a stop still works

    _age_sighting(cards, key)
    poll(_tf())
    assert _state(cards, key) == ("done", "done")


@pytest.mark.parametrize("between", ["generating", "failed"])
def test_a_changed_listing_starts_the_wait_again(client, cards, poll, monkeypatch, between):
    monkeypatch.setattr(card_intake, "_POLL_GRACE", timedelta(minutes=10))
    key = _testing(client, cards)

    poll(_tf())
    _age_sighting(cards, key)
    poll(_tf(between))
    poll(_tf())

    assert _state(cards, key) == ("dispatched", "in_progress")


# ── races and guards ─────────────────────────────────────────────────────────


def test_an_event_that_lands_during_a_poll_wins(client, cards, poll, monkeypatch):
    key, _ = _coded(client, cards)
    real = card_intake._settle
    landed = []

    def event_first(*args, **kwargs):
        if not landed:
            landed.append(True)
            complete(client, "aifactory", "ev-fail", status="failed")
        return real(*args, **kwargs)

    monkeypatch.setattr(card_intake, "_settle", event_first)
    poll(_af("human_review", "completed"))

    assert _state(cards, key, "code") == ("failed", "blocked")


def _dispatched(store, stage="code", card_key=None, **extra):
    """A card with one stage in flight, written straight into the store."""
    card = store.create(CardCreate(title="t", card_key=card_key))
    entry = {
        "status": "dispatched",
        "run_id": f"r-{card.card_key}",
        "dispatched_at": datetime.now(UTC).isoformat(),
        "listed_id": "task-7",
        **extra,
    }
    store.update_stage_runs(card.card_key, lambda _runs: ({stage: entry}, {}))
    return card.card_key


def _status(store, key, stage="code"):
    return store.get(key).stage_runs[stage]["status"]


def test_an_id_two_attempts_claim_settles_neither(cards, poll):
    keys = [_dispatched(cards), _dispatched(cards)]

    poll(_af("done"))

    assert [_status(cards, k) for k in keys] == ["dispatched", "dispatched"]


def test_a_tfactory_key_two_tenants_share_settles_neither(cards):
    # Only one is in flight: the other's test is over, and the row could be its.
    stores = [cards.scoped("a"), cards.scoped("b")]
    sent = {"card_key": "task-7", "upstream_project": TF_PROJECT}
    _dispatched(stores[0], "test", **sent)
    _dispatched(stores[1], "test", status="done", **sent)

    card_intake.apply_polled(cards, _tf().list_items(), settings=Settings(multi_tenant=True))

    assert [_status(s, "task-7", "test") for s in stores] == ["dispatched", "done"]


@pytest.mark.parametrize("multi_tenant", [True, False])
def test_another_tenants_card_is_settled_in_its_own_tenant(cards, multi_tenant):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _dispatched(stores[0], card_key="FCT-9", listed_id="other")
    _dispatched(stores[1], card_key="FCT-9")

    card_intake.apply_polled(
        cards, _af("done").list_items(), settings=Settings(multi_tenant=multi_tenant)
    )

    assert [_status(s, "FCT-9") for s in stores] == ["dispatched", "done"]


def test_a_stopping_stage_ends_stopped(client, cards, poll, upstream):
    key = _running(client)

    def stopping(runs):
        runs["plan"]["status"] = "stopping"
        return runs, {}

    cards.update_stage_runs(key, stopping)

    poll(_planned())

    assert _state(cards, key, "plan") == ("stopped", "blocked")
    assert len(upstream.calls) == 1


def test_a_lapsed_claim_is_sent_again(client, cards, upstream):
    key = _running(client)

    def claimed(runs):
        runs["plan"]["status"] = "done"
        runs["code"]["claimed_at"] = "2026-01-01T00:00:00+00:00"
        return runs, {}

    seen = cards.update_stage_runs(key, claimed)
    card_intake._advance(
        cards, seen, settings=None, transport=upstream.transport(), on_dispatch=None
    )

    assert _entry(cards, key, "code")["status"] == "dispatched"


def test_a_polled_dispatch_is_audited(client, poll, audit):
    _running(client)

    poll(_planned())

    assert "progress-poll" in str(audit.list())


def test_an_old_entry_matches_on_its_ref_without_the_prefix(cards, poll):
    key = _dispatched(cards, listed_id=None, ref="af-task-7")

    poll(_af("done"))

    assert _status(cards, key) == "done"


def test_aifactory_errors_for_review_is_a_failure(cards, poll):
    key = _dispatched(cards)

    poll(_af("human_review", "errors"))

    assert _status(cards, key) == "failed"


def test_a_time_without_a_zone_is_utc(cards, poll):
    key = _dispatched(cards)

    poll(_af("done", at=(datetime.now(UTC) + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S")))

    assert _status(cards, key) == "done"


def test_one_broken_card_does_not_stop_the_others(cards, poll):
    broken = _dispatched(cards, listed_id="task-8", dispatched_at="2026-01-01T00:00:00+00:00")
    cards.update_stage_runs(broken, _break)
    key = _dispatched(cards)

    other = _listing(
        AIFactoryAdapter, id="task-8", correlation_key="task-8", status="done", updated_at=_later()
    )
    poll(_Both(other, _af("done")))

    assert _status(cards, key) == "done"


def _break(runs):
    # A sighting with no time: reading it raises inside this card's handling.
    runs["code"]["polled"] = {"run_id": runs["code"]["run_id"], "result": "done"}
    return runs, {}


class _Both:
    def __init__(self, *adapters):
        self.adapters = adapters

    def list_items(self):
        return [item for a in self.adapters for item in a.list_items()]


def test_a_failing_settle_does_not_stop_the_poll(audit):
    class Gone:
        def stage_run_cards(self):
            raise RuntimeError("database gone")

    card_ops.settle_polled(Gone(), audit, _tf().list_items(), endpoint="progress-poll")


def test_the_listed_id_is_matched_when_the_key_is_an_issue(client, cards, poll, upstream):
    upstream.body = {"correlation_key": "gh-o-r-12", "session_id": "sess-9"}
    key = _running(client)

    poll(_listing(PFactoryAdapter, session_id="sess-9", status="emitted"))

    assert _entry(cards, key, "plan")["status"] == "done"


# ── a TFactory result is matched to the project it was sent to ───────────────


def test_a_tfactory_result_of_another_project_is_ignored(client, cards, poll):
    key = _testing(client, cards)
    assert _entry(cards, key, "test")["upstream_project"] == TF_PROJECT

    poll(_tf(project="other"))

    assert _state(cards, key) == ("dispatched", "in_progress")


def test_a_tfactory_attempt_with_no_project_is_not_settled(cards, poll):
    key = _dispatched(cards, "test", card_key="task-7")

    poll(_tf(project=None))

    assert _status(cards, key, "test") == "dispatched"


# ── every write checks the attempt again, under the lock ─────────────────────


def _edit(cards, key, stage="code", **fields):
    def mutate(runs):
        runs[stage] = {**runs[stage], **fields}
        return runs, {}

    return cards.update_stage_runs(key, mutate)


@pytest.mark.parametrize("moved", [{"status": "stopped"}, {"run_id": "newer"}])
def test_no_sighting_is_kept_for_an_attempt_that_moved_on(cards, moved):
    key = _dispatched(cards)
    seen = cards.get(key)
    _edit(cards, key, **moved)
    after = cards.get(key)

    card_intake._held(cards, seen, Stage.CODE, seen.stage_runs["code"], "done")

    assert cards.get(key) == after


def test_an_unchanged_sighting_is_not_written_again(cards):
    key = _dispatched(cards)
    seen = cards.get(key)
    card_intake._held(cards, seen, Stage.CODE, seen.stage_runs["code"], "done")
    first = cards.get(key)

    card_intake._held(cards, first, Stage.CODE, first.stage_runs["code"], "done")

    assert cards.get(key) == first


def test_a_sighting_already_cleared_is_not_written_again(cards):
    key = _dispatched(cards)
    stale = {**cards.get(key).stage_runs["code"], "polled": {"result": "done"}}
    before = cards.get(key)

    card_intake._held(cards, before, Stage.CODE, stale, None)

    assert cards.get(key) == before


def test_nothing_is_locked_when_there_is_nothing_to_clear(cards):
    key = _dispatched(cards, polled=None)
    card = cards.get(key)

    class NoWrite:
        def update_stage_runs(self, *_a):
            raise AssertionError("locked for nothing")

    assert not card_intake._held(NoWrite(), card, Stage.CODE, card.stage_runs["code"], None)


def _around_settle(monkeypatch, *, before=None, after=None):
    real = card_intake._settle

    def settle(*args, **kwargs):
        if before:
            before()
        settled = real(*args, **kwargs)
        if after:
            after()
        return settled

    monkeypatch.setattr(card_intake, "_settle", settle)


def test_a_newer_attempt_that_appears_during_a_poll_is_left_alone(cards, poll, monkeypatch):
    key = _dispatched(cards)
    _around_settle(monkeypatch, before=lambda: _edit(cards, key, run_id="newer"))

    poll(_af("done"))

    assert _state(cards, key, "code") == ("dispatched", "backlog")


# ── the card status is the one the event path would leave ────────────────────


def _records(cards, **stages):
    """A card holding these stage records; ``code`` is the one a poll can see."""
    card = cards.create(CardCreate(title="t"))
    runs = {
        stage: {
            "status": status,
            "run_id": f"r-{stage}",
            "dispatched_at": datetime.now(UTC).isoformat(),
        }
        for stage, status in stages.items()
    }
    listed = "code" if "code" in runs else "plan"
    runs[listed]["upstream_id"] = "task-7"  # no ``listed_id``: nothing is sent after
    cards.update_stage_runs(card.card_key, lambda _runs: (runs, {"status": "in_progress"}))
    return card.card_key


@pytest.mark.parametrize(
    ("others", "expected"),
    [
        ({"test": "failed"}, "blocked"),
        ({"test": "dispatched"}, "in_progress"),
        ({"test": "queued"}, "in_progress"),
        ({"test": "done"}, "done"),
    ],
)
def test_the_other_stages_decide_the_card_status(cards, poll, others, expected):
    key = _records(cards, code="dispatched", **others)

    poll(_af("done"))

    assert _state(cards, key, "code") == ("done", expected)


def test_a_polled_plan_alone_is_not_done(cards, poll):
    key = _records(cards, plan="dispatched")

    poll(_planned())

    assert _state(cards, key, "plan") == ("done", "in_progress")


def test_a_stopped_stage_keeps_the_card_status(cards, poll):
    key = _records(cards, code="dispatched", test="stopped")
    cards.update(key, {"status": "blocked"})

    poll(_af("done"))

    assert _state(cards, key, "code") == ("done", "blocked")


def test_a_failed_stage_redispatched_during_a_poll_stays_running(cards, poll, monkeypatch):
    key = _records(cards, plan="failed", code="dispatched")
    _edit(cards, key, listed_id="task-7")

    def redispatch():
        _edit(cards, key, "plan", status="dispatched", run_id="again")
        cards.update(key, {"status": "in_progress"})

    _around_settle(monkeypatch, after=redispatch)
    poll(_af("done"))

    assert _state(cards, key, "code") == ("done", "in_progress")


# ── a claim too old to send ──────────────────────────────────────────────────


def test_a_stalled_claim_sends_nothing(client, cards, upstream, monkeypatch):
    key = _running(client)
    seen = _edit(cards, key, "plan", status="done")
    real = card_intake._claim
    stalled = datetime.now(UTC) - timedelta(seconds=card_intake._STOP_RELAY_SEND_WINDOW_S + 1)

    def slow(*args, **kwargs):
        store = args[0]
        assert not isinstance(real(*args, **kwargs), dict)
        return _edit(store, key, "code", claimed_at=stalled.isoformat())

    monkeypatch.setattr(card_intake, "_claim", slow)
    card_intake._advance(
        cards, seen, settings=None, transport=upstream.transport(), on_dispatch=None
    )

    assert _entry(cards, key, "code")["status"] == "queued"
    assert len(upstream.calls) == 1


def test_an_id_two_rows_list_settles_nothing(cards, poll):
    key = _dispatched(cards)

    poll(_Both(_af("done"), _af("failed")))

    assert _status(cards, key) == "dispatched"


def test_an_unsettled_stage_sends_nothing_after_it(client, cards, upstream, poll, monkeypatch):
    key = _running(client)
    _around_settle(
        monkeypatch,
        before=lambda: _edit(cards, key, "plan", status="queued", run_id="newer"),
    )

    poll(_planned())

    assert _entry(cards, key, "plan")["run_id"] == "newer"
    assert len(upstream.calls) == 1


@pytest.mark.parametrize("moved", [{"status": "stopped"}, {"run_id": "newer"}])
def test_a_stage_that_moved_on_is_not_claimed(client, cards, upstream, moved):
    key = _running(client)
    seen = _edit(cards, key, "plan", status="done")
    _edit(cards, key, **moved)

    card_intake._advance(
        cards, seen, settings=None, transport=upstream.transport(), on_dispatch=None
    )

    assert len(upstream.calls) == 1


def test_a_live_claim_is_not_sent_again(client, cards, upstream):
    key = _running(client)
    seen = _edit(cards, key, "plan", status="done")
    _edit(cards, key, claimed_at=datetime.now(UTC).isoformat())  # the first send is out

    card_intake._advance(
        cards, seen, settings=None, transport=upstream.transport(), on_dispatch=None
    )

    assert len(upstream.calls) == 1


# ── the claim (#673) ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("stage", "status"),
    [("test", s) for s in ("dispatched", "failed", "stopping", "stopped")] + [("plan", "queued")],
)
def test_a_claim_checks_the_whole_sequence(client, cards, upstream, stage, status):
    key = _running(client)
    seen = _edit(cards, key, "plan", status="done")
    _edit(cards, key, stage, status=status)  # lands after the advance read the card

    card_intake._advance(
        cards, seen, settings=None, transport=upstream.transport(), on_dispatch=None
    )

    assert _status(cards, key) == "queued"
    assert len(upstream.calls) == 1


def _claimed(client, cards, age=0) -> str:
    """A ``run`` card whose code stage was claimed ``age`` seconds ago, nothing sent."""
    key = _running(client)
    _edit(cards, key, "plan", status="done")
    stamp = datetime.now(UTC) - timedelta(seconds=age)
    _edit(cards, key, claimed_at=stamp.isoformat())
    return key


def test_a_stop_is_refused_while_the_send_is_claimed(client, cards):
    key = _claimed(client, cards)

    body = stop(client, key, _entry(cards, key, "code"))

    assert (body["outcome"], body["reason"]) == ("refused", "stop_in_progress")
    assert _status(cards, key) == "queued"


@pytest.mark.parametrize("action", ["code", "run"])
def test_a_person_is_refused_while_the_send_is_claimed(client, cards, upstream, action):
    key = _claimed(client, cards)

    resp = act(client, key, action)

    assert resp.status_code == 409, resp.text
    assert "try again" in resp.text
    assert len(upstream.calls) == 1


@pytest.mark.parametrize("action", ["code", "run"])
def test_a_person_can_run_a_stage_whose_claimer_died(client, cards, upstream, action):
    key = _claimed(client, cards, age=card_intake._STOP_RELAY_GRACE_S + 1)

    resp = act(client, key, action)

    assert resp.status_code == 200, resp.text
    assert _status(cards, key) == "dispatched"
    assert len(upstream.calls) == 2


def test_a_stale_run_does_not_requeue_a_claimed_stage(client, cards, upstream):
    key = _running(client)
    seen = _edit(cards, key, "plan", status="done")
    run_id = _entry(cards, key, "code")["run_id"]
    _edit(cards, key, claimed_at=datetime.now(UTC).isoformat())

    result = card_intake.start_sequence(cards, seen, transport=upstream.transport())

    assert result["dispatched"] is False
    assert _entry(cards, key, "code")["run_id"] == run_id
    assert len(upstream.calls) == 1


def test_a_deleted_card_still_claims_its_ids(cards, poll):
    keys = [_dispatched(cards), _dispatched(cards)]
    deleted = cards.delete(keys[1])
    assert deleted

    poll(_af("done"))

    assert _status(cards, keys[0]) == "dispatched"


def test_a_deleted_card_is_not_settled(cards, poll, monkeypatch):
    key = _dispatched(cards)
    deleted = cards.delete(key)
    assert deleted
    writes = []
    monkeypatch.setattr(cards, "update_stage_runs", lambda *args, **_kw: writes.append(args))
    monkeypatch.setattr(cards, "scoped", lambda _tenant: cards)

    poll(_af("done"))

    assert writes == []


# ── a poll leaves the status an event would (#673) ───────────────────────────

_STAGES = card_intake.SEQUENCE
_OTHERS = (None, "queued", "dispatched", "done", "failed", "refused", "stopped")
# What the timeline says for a stage in that state. A refused dispatch has no task.
_SLICE = {"dispatched": "running", "done": "completed", "failed": "failed"}


def _record(state, stage, task_id):
    if state is None:
        return None
    entry = {"status": "failed" if state == "refused" else state, "run_id": f"r-{stage.value}"}
    entry["service"] = card_intake.STAGE_SERVICE[stage].value
    if state not in ("queued", "refused"):
        entry["dispatched_at"] = datetime.now(UTC).isoformat()
        entry["listed_id"] = task_id
        entry["upstream_project"] = TF_PROJECT
    return entry


@pytest.mark.parametrize("sends", [True, False])
@pytest.mark.parametrize("outcome", ["completed", "failed"])
@pytest.mark.parametrize("settled", _STAGES)
def test_a_polled_status_is_the_one_an_event_leaves(  # noqa: PLR0913 — the matrix
    cards, upstream, settled, outcome, sends, monkeypatch
):
    # No events are stored here: hand apply_status the slices as they are.
    monkeypatch.setattr(card_intake.card_scope, "scoped_item", lambda _s, _c, item: (item, []))
    settings = Settings(intake_project_id="proj-1")
    if not sends:
        for endpoint in (
            card_intake.PFACTORY_INTAKE_ENDPOINT,
            card_intake.AIFACTORY_INTAKE_ENDPOINT,
            card_intake.TFACTORY_INTAKE_ENDPOINT,
        ):
            upstream.fail_at(endpoint)
    others = [s for s in _STAGES if s is not settled]
    differ = []
    for n, states in enumerate(product(_OTHERS, repeat=2)):
        by_stage = dict(zip(others, states, strict=True)) | {settled: "dispatched"}
        left = []
        for path in ("event", "poll"):
            task = f"{path}-{n}"
            card = cards.create(
                CardCreate(
                    title="t",
                    tier="hard",
                    acceptance_criteria=["AC#1: it ships"],
                    correlation_key=task,
                )
            )
            runs = {
                s.value: _record(by_stage[s], s, task if s is settled else f"{task}-{s.value}")
                for s in _STAGES
                if by_stage[s] is not None
            }
            cards.update_stage_runs(card.card_key, lambda _r, v=runs: (v, {}))
            if path == "event":
                slices = {
                    card_intake.STAGE_SERVICE[s].value: ServiceState(
                        task_id=task if s is settled else f"{task}-{s.value}", status=status
                    )
                    for s in _STAGES
                    if (status := outcome if s is settled else _SLICE.get(by_stage[s]))
                }
                item = WorkItem(correlation_key=task).model_copy(update=slices)
                card_intake.apply_status(
                    cards, item, settings=settings, transport=upstream.transport()
                )
            else:
                listed = AdapterItem(
                    correlation_key="x",
                    service=card_intake.STAGE_SERVICE[settled],
                    task_id=task,
                    listed_project=TF_PROJECT,
                    result=outcome,
                    result_at=_later(),
                )
                card_intake.apply_polled(
                    cards, [listed], settings=settings, transport=upstream.transport()
                )
            after = cards.get(card.card_key)
            left.append((after.status, [card_intake.stage_status(after, s) for s in _STAGES]))
            cards.update_stage_runs(card.card_key, lambda _r: ({}, {}))  # out of the next poll
        if left[0] != left[1]:
            differ.append((states, left))
    assert differ == []


def test_a_refused_claim_is_not_audited(client, cards, upstream):
    key = _claimed(client, cards)
    told = []

    card_intake._advance(
        cards,
        cards.get(key),
        settings=None,
        transport=upstream.transport(),
        on_dispatch=lambda *args: told.append(args),
    )

    assert told == []


def test_the_status_is_written_with_the_verdict(client, cards, poll, monkeypatch):
    key = _testing(client, cards)

    def crash(*_args, **_kwargs):
        raise RuntimeError

    monkeypatch.setattr(card_intake, "_advance", crash)
    poll(_tf())

    assert _state(cards, key) == ("done", "done")


def test_a_refused_claim_keeps_its_marker_internal(client, cards, upstream, monkeypatch):
    key = _running(client)
    monkeypatch.setattr(card_intake, "_claim", lambda *a, **k: {"reason": "superseded: test"})

    resp = act(client, key, "code")

    assert "superseded: test" in resp.text
    assert "unclaimed" not in resp.text
    assert len(upstream.calls) == 1


def _status_json(**counts):
    """The task route's answer; only it has the verdict counts (#779)."""
    return {"status_json": {"status": "triaged", **counts}}


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        (
            _status_json(verdicts_count=16, accepted_count=14, rejected_count=2),
            ("failed", "blocked"),
        ),
        (_status_json(verdicts_count=3, accepted_count=2, flagged_count=1), ("done", "done")),
        (None, ("done", "done")),  # an older TFactory, or the task is gone
    ],
)
def test_a_lost_event_still_finds_the_rejects(client, cards, poll, detail, expected):
    key = _testing(client, cards)
    adapter = _tf("triaged")
    adapter._get_detail = lambda _path: detail

    poll(adapter)

    assert _state(cards, key) == expected
    if expected[0] == "failed":
        assert "tests rejected: 2 of 16" in _entry(cards, key, "test")["detail"]


def test_unreadable_counts_wait_for_the_next_poll(client, cards, poll):
    key = _testing(client, cards)
    adapter = _tf("triaged")

    def down(_path):
        raise AdapterError("tfactory: down")

    adapter._get_detail = down
    poll(adapter)

    assert _state(cards, key) == ("dispatched", "in_progress")


def test_the_poll_loop_asks_tfactory_about_rejects(client, cards, items, audit, monkeypatch):
    key = _testing(client, cards)

    def adapter():
        tf = _tf("triaged")
        tf._get_detail = lambda _path: _status_json(verdicts_count=2, rejected_count=1)
        return tf

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(progress, "build_adapters", lambda _s: [adapter()])
    monkeypatch.setattr(progress, "get_store", lambda: items)
    monkeypatch.setattr(progress, "get_cards_store", lambda: cards)
    monkeypatch.setattr(progress, "get_audit_store", lambda: audit)
    monkeypatch.setattr(progress.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(progress._poll_loop(progress.LiveProgressHub(), _Manager(), Settings(), 0))

    assert _state(cards, key) == ("failed", "blocked")


def test_rejects_found_by_the_poll_can_be_sent_back(client, cards, items, audit, upstream):
    """#779 F3: the work item, which both Reject gates read, learns of them."""
    key = _testing(client, cards)
    adapter = _tf("triaged")
    adapter._get_detail = lambda _path: _status_json(accepted_count=14, rejected_count=2)
    card_ops.settle_polled(
        cards,
        audit,
        adapter.list_items(),
        endpoint="t",
        transport=upstream.transport(),
        rejected=partial(progress._record_rejects, items, adapter.rejected_tests),
    )
    state = ServiceState(task_id="task-7", status="triaged", extra={"project_id": TF_PROJECT})
    items.upsert_snapshot("task-7", Service.TFACTORY, state)  # the next poll's list

    item = items.get("task-7")
    assert _state(cards, key) == ("failed", "blocked")
    assert item.tfactory.status == TESTS_REJECTED
    assert "tests rejected: 2" in item.tfactory.extra["halt_reason"]

# ruff: noqa: F811 - pytest passes the imported fixtures by name
"""A card shows the results of the runs it sent itself (#748).

The card's ``correlation_key`` is set by its first dispatch and kept, while each
service stores a run under that run's own key. These tests read cards through the
MCP tools and pin which stored run each stage, attempt list and total comes from.
"""

from __future__ import annotations

import pytest
from cfactory import config
from cfactory.models import Service, ServiceState, TokenUsage, WorkerUsage

# The fixtures and helpers of the scoped reads this extends (#583).
from test_scoped_reads import (  # noqa: F401 - pytest fixtures
    _T0,
    _card,
    _event,
    _mcp,
    _miss,
    _repos,
    _restore_keystore,
    audit,
    cards,
    client,
    items,
    upstream,
)

OLD, NEW = "425-notes", "426-notes"
B1, B2 = "proj:183-page", "proj:184-page"


def _run(service: str, task: str, *, ref: str | None = None, **fields) -> dict:
    """One dispatch record, as ``dispatch_stage`` stores it."""
    return {
        "service": service,
        "status": "dispatched",
        "dispatched_at": _T0.isoformat(),
        "ref": ref or task,
        "upstream_id": task,
        "listed_id": task,
        "upstream_project": None,
        **fields,
    }


def _plan(task: str, **fields) -> dict:
    return _run("pfactory", task, **fields)


def _build(task: str, **fields) -> dict:
    return _run("aifactory", task, ref=f"af-{task}", **fields)


def _poll(items, key: str, service: Service, task: str, status: str, **extra) -> None:
    items.upsert_snapshot(key, service, ServiceState(task_id=task, status=status, extra=extra))


def _read(client, card, tool: str = "workitem") -> dict:
    return _mcp(
        client,
        f"cfactory_get_{tool}",
        repository_id=card.repository_id,
        card_key=card.card_key,
    )


def _ids(view: dict, stage: str) -> list[tuple[str, str]]:
    return [(a["task_id"], a["status"]) for a in view["attempts"][stage]]


@pytest.fixture
def repo(cards) -> int:
    return _repos(cards, "acme/one")[0]


@pytest.fixture
def planned_twice(cards, repo):
    """FCT-173: planned, stopped, planned again; the key still names the first session."""
    return _card(
        cards,
        "planned twice",
        correlation_key=OLD,
        repository_id=repo,
        stage_runs={"plan": _plan(NEW, history=[_plan(OLD, status="stopped")])},
    )


@pytest.fixture
def built_twice(cards, repo):
    """FCT-171: the same for a build."""
    return _card(
        cards,
        "built twice",
        correlation_key=f"af-{B1}",
        repository_id=repo,
        stage_runs={"code": _build(B2, history=[_build(B1, status="stopped")])},
    )


# ── a stage sent again (O1, O3) ───────────────────────────────────────────────


def test_a_plan_sent_again_shows_the_new_session(client, items, planned_twice):
    items.upsert_from_event(
        _event("e1", "pfactory", OLD, status="discarded", correlation_key=f"pf-{OLD}")
    )
    _poll(items, OLD, Service.PFACTORY, OLD, "discarded")

    before = _read(client, planned_twice)
    assert before["pfactory"]["task_id"] is None  # not the stopped session's result
    assert _ids(before, "plan") == [(OLD, "discarded")]

    _poll(items, NEW, Service.PFACTORY, NEW, "awaiting_approval")
    after = _read(client, planned_twice)
    assert (after["pfactory"]["task_id"], after["pfactory"]["status"]) == (NEW, "awaiting_approval")
    assert _ids(after, "plan") == [(OLD, "discarded"), (NEW, "awaiting_approval")]
    assert after["filtered"] is True
    assert after["correlation_key"] == OLD


def test_a_discarded_plan_is_read_from_the_closing_events_row(client, items, planned_twice):
    items.upsert_from_event(
        _event("e2", "pfactory", NEW, status="discarded", correlation_key=f"pf-{NEW}")
    )
    view = _read(client, planned_twice)
    assert (view["pfactory"]["task_id"], view["pfactory"]["status"]) == (NEW, "discarded")
    assert [e["id"] for e in _read(client, planned_twice)["timeline"]] == ["e2"]


def test_a_build_sent_again_shows_the_new_build(client, items, built_twice):
    items.upsert_from_event(
        _event("e1", "aifactory", B1, status="failed", correlation_key=f"af-{B1}")
    )
    before = _read(client, built_twice)
    assert before["aifactory"]["task_id"] is None
    assert _ids(before, "code") == [(B1, "failed")]

    _poll(items, f"af-{B2}", Service.AIFACTORY, B2, "in_progress")
    after = _read(client, built_twice)
    assert (after["aifactory"]["task_id"], after["aifactory"]["status"]) == (B2, "in_progress")
    assert _ids(after, "code") == [(B1, "failed"), (B2, "in_progress")]


def test_a_late_event_of_the_stopped_build_does_not_replace_the_new_one(client, items, cards, repo):
    """Both builds report under one issue key: the late event takes the stored slice."""
    card = _card(
        cards,
        "one issue key",
        correlation_key="acme/one#7",
        repository_id=repo,
        stage_runs={"code": _build(B2, history=[_build(B1, status="stopped")])},
    )
    items.upsert_from_event(_event("n", "aifactory", B2, minute=1, correlation_key="acme/one#7"))
    items.upsert_from_event(
        _event("o", "aifactory", B1, status="failed", minute=2, correlation_key="acme/one#7")
    )
    assert items.get("acme/one#7").aifactory.task_id == B1

    view = _read(client, card)
    assert (view["aifactory"]["task_id"], view["aifactory"]["status"]) == (B2, "completed")
    assert sorted(_ids(view, "code")) == [(B1, "failed"), (B2, "completed")]


def test_an_unanswered_press_keeps_the_earlier_run(client, items, cards, repo):
    """A new send that has no id yet says nothing: the run before it still stands (#713)."""
    pressed = {"service": "aifactory", "status": "queued", "pressed": True, "history": [_build(B1)]}
    card = _card(
        cards,
        "pressed",
        correlation_key=f"af-{B1}",
        repository_id=repo,
        stage_runs={"code": pressed},
    )
    items.upsert_from_event(_event("e", "aifactory", B1, correlation_key=f"af-{B1}"))
    assert _read(client, card)["aifactory"]["task_id"] == B1


# ── planned, then built (O2) ──────────────────────────────────────────────────


@pytest.mark.parametrize("key", [f"af-{B1}", "acme/one#7"])
@pytest.mark.parametrize("plan", [_plan(OLD), {"service": "pfactory", "ref": OLD}])
def test_a_planned_and_built_card_shows_both(  # noqa: PLR0913 - fixtures and parameters
    client, items, cards, repo, key, plan
):
    """The dispatch record is the same; only the row the build ended up on differs."""
    card = _card(
        cards,
        "both",
        correlation_key=OLD,
        repository_id=repo,
        stage_runs={"plan": plan, "code": _build(B1)},
    )
    items.upsert_from_event(_event("p", "pfactory", OLD, status="approved", correlation_key=OLD))
    items.upsert_from_event(_event("c", "aifactory", B1, minute=1, correlation_key=key))

    view = _read(client, card)
    assert (view["pfactory"]["task_id"], view["pfactory"]["status"]) == (OLD, "approved")
    assert (view["aifactory"]["task_id"], view["aifactory"]["status"]) == (B1, "completed")
    assert [e["id"] for e in view["timeline"]] == ["p", "c"]
    assert "completed" in str(_read(client, card, "timeline"))


def test_a_build_named_only_by_an_event_is_found(client, items, cards, repo):
    """Another task took the slice of a row that is not under the card's key."""
    card = _card(
        cards,
        "only an event",
        correlation_key=OLD,
        repository_id=repo,
        stage_runs={"plan": _plan(OLD), "code": _build(B1)},
    )
    items.upsert_from_event(_event("c", "aifactory", B1, correlation_key="acme/one#7"))
    items.upsert_from_event(
        _event(
            "x", "aifactory", "proj:999-x", status="failed", minute=1, correlation_key="acme/one#7"
        )
    )
    view = _read(client, card)
    assert (view["aifactory"]["task_id"], view["aifactory"]["status"]) == (B1, "completed")
    assert [e["id"] for e in view["timeline"]] == ["c"]


# ── only what a report says about this run ────────────────────────────────────


def test_a_polled_run_does_not_show_the_earlier_runs_usage(client, items, built_twice):
    key = f"af-{B2}"  # the row is reused: a poll keeps the usage it cannot know
    items.upsert_from_event(
        _event(
            "e", "aifactory", B1, correlation_key=key, usage=TokenUsage(input_tokens=9, cost_usd=5)
        )
    )
    _poll(items, key, Service.AIFACTORY, B2, "in_progress")
    assert items.get(key).aifactory.usage is not None

    state = _read(client, built_twice)["aifactory"]
    assert (state["task_id"], state["usage"], state["workers"]) == (B2, None, {})


def test_a_heartbeat_does_not_make_an_older_report_the_newest(client, items, built_twice):
    items.upsert_from_event(
        _event("a", "aifactory", B2, status="failed", minute=1, correlation_key="acme/one#7")
    )
    items.upsert_from_event(_event("b", "aifactory", B2, minute=5, correlation_key=f"af-{B2}"))
    items.upsert_from_event(
        _event(
            "h",
            "tfactory",
            "t",
            status="running",
            phase="worker_progress",
            minute=9,
            correlation_key="acme/one#7",
            worker=WorkerUsage(worker_id="w"),
        )
    )
    rows = items.get("acme/one#7"), items.get(f"af-{B2}")
    assert rows[0].updated_at > rows[1].updated_at
    assert _read(client, built_twice)["aifactory"]["status"] == "completed"


def test_a_workers_event_on_another_row_does_not_blank_the_status(client, items, built_twice):
    _poll(items, f"af-{B2}", Service.AIFACTORY, B2, "in_progress")
    items.upsert_from_event(_event("x", "aifactory", "proj:9-x", correlation_key="acme/one#7"))
    worker = WorkerUsage(worker_id="w")
    items.upsert_from_event(
        _event("w", "aifactory", B2, phase="worker", correlation_key="acme/one#7", worker=worker)
    )
    state = _read(client, built_twice)["aifactory"]
    assert (state["task_id"], state["status"]) == (B2, "in_progress")


def test_a_stopped_plan_never_waits_for_approval(client, items, planned_twice):
    _poll(items, OLD, Service.PFACTORY, OLD, "awaiting_approval")
    _poll(items, NEW, Service.PFACTORY, NEW, "awaiting_approval")
    plans = _read(client, planned_twice)["attempts"]["plan"]
    assert [(p["task_id"], p["approval_pending"]) for p in plans] == [(OLD, False), (NEW, True)]


def test_events_without_an_id_are_all_kept(client, items, built_twice):
    for minute in (1, 2):
        items.upsert_from_event(
            _event(None, "aifactory", B2, minute=minute, correlation_key=f"af-{B2}")
        )
    assert len(_read(client, built_twice)["timeline"]) == 2


@pytest.fixture
def tested(cards, repo):
    """A test TFactory re-ran: the same task id and project for both attempts."""

    def make(**current) -> object:
        first = _run("tfactory", "009-page", upstream_project="p1", ref="p1:009-page")
        return _card(
            cards,
            "tested",
            correlation_key="k",
            repository_id=repo,
            stage_runs={"plan": _plan(OLD), "test": {**first, **current}},
        )

    return make


def _tested_event(event_id: str, status: str, minute: int, project: str | None = "p1"):
    event = _event(
        event_id, "tfactory", "009-page", status=status, minute=minute, correlation_key="k9"
    )
    return event.model_copy(update={"project_id": project, "updated_at": event.time})


@pytest.mark.parametrize("zone", ["+00:00", ""])
def test_a_re_run_test_waits_for_its_own_report(client, items, tested, zone):
    first = _run("tfactory", "009-page", upstream_project="p1", ref="p1:009-page")
    sent = _T0.replace(minute=30, tzinfo=None).isoformat() + zone
    card = tested(reran=True, dispatched_at=sent, history=[first])
    items.upsert_from_event(_tested_event("t1", "failed", 10))
    before = _read(client, card)
    assert before["tfactory"]["task_id"] is None
    assert _ids(before, "test") == [("009-page", "failed")]

    worker = _tested_event("w", "running", 35).model_copy(
        update={"phase": "worker", "worker": WorkerUsage(worker_id="w")}
    )
    items.upsert_from_event(worker)  # a worker's event leaves the old status standing
    assert _read(client, card)["tfactory"]["status"] is None

    items.upsert_from_event(_tested_event("t2", "completed", 40))
    after = _read(client, card)
    assert after["tfactory"]["status"] == "completed"
    assert _ids(after, "test") == [("009-page", "completed")]


@pytest.mark.parametrize("project", ["p2", None])
def test_a_test_of_another_or_unknown_project_is_not_shown(client, items, tested, project):
    card = tested()
    items.upsert_from_event(_event("p", "pfactory", OLD, correlation_key=OLD))
    items.upsert_from_event(_tested_event("t", "completed", 10, project))
    view = _read(client, card)
    assert view["pfactory"]["task_id"] == OLD
    assert (view["tfactory"]["task_id"], view["attempts"]["test"]) == (None, [])


@pytest.mark.parametrize("project", ["p2", None])
def test_a_test_of_another_project_on_the_cards_own_row_is_not_shown(
    client, items, cards, repo, project
):
    card = _card(
        cards,
        "own row",
        correlation_key="k9",
        repository_id=repo,
        stage_runs={"test": _run("tfactory", "009-page", ref="k9", upstream_project="p1")},
    )
    items.upsert_from_event(_tested_event("t", "completed", 10, project))
    assert _read(client, card)["tfactory"]["task_id"] is None


# ── never another repository's or tenant's run (O4) ───────────────────────────


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("where", ["other repository", "unverifiable"])
def test_a_run_another_repository_recorded_is_shown_to_neither(  # noqa: PLR0913 - fixtures and parameters
    client,
    items,
    cards,
    repo,
    deleted,
    where,
):
    """The other card has another key, so only its record of the run tells."""
    (two,) = _repos(cards, "acme/two")
    mine = _card(
        cards,
        "mine",
        correlation_key=f"af-{B1}",
        repository_id=repo,
        stage_runs={"code": _build(B1)},
    )
    items.upsert_from_event(_event("e", "aifactory", B1, correlation_key=f"af-{B1}"))
    assert _read(client, mine)["aifactory"]["task_id"] == B1

    other = _card(
        cards,
        "theirs",
        correlation_key="elsewhere",
        repository_id=two if where == "other repository" else None,
        stage_runs={"code": _build("proj:200-z", history=[_build(B1)])},
    )
    if deleted:
        cards.delete(other.card_key)
    view = _read(client, mine)
    assert (view["aifactory"]["task_id"], view["timeline"]) == (None, [])
    assert _mcp(client, "cfactory_get_rollups", repository_id=repo)["total_events"] == 0


def test_another_cards_run_on_my_row_is_not_shown(client, items, cards, repo):
    """My only run is mine alone, but the row under my key holds a foreign run too."""
    (two,) = _repos(cards, "acme/two")
    mine = _card(
        cards,
        "mine",
        correlation_key="shared#1",
        repository_id=repo,
        stage_runs={"plan": _plan(OLD, ref="shared#1")},
    )
    _card(
        cards,
        "theirs",
        correlation_key="elsewhere",
        repository_id=two,
        stage_runs={"code": _build(B1)},
    )
    items.upsert_from_event(_event("p", "pfactory", OLD, correlation_key="shared#1"))
    items.upsert_from_event(_event("c", "aifactory", B1, minute=1, correlation_key="shared#1"))
    view = _read(client, mine)
    assert (view["pfactory"]["task_id"], view["aifactory"]["task_id"]) == (OLD, None)
    assert [e["id"] for e in view["timeline"]] == ["p"]
    totals = _mcp(client, "cfactory_get_rollups", repository_id=repo)
    assert totals["total_events"] == 1


def test_another_tenants_row_and_record_are_kept_apart(client, items, cards, monkeypatch):
    monkeypatch.setenv("CFACTORY_MULTI_TENANT", "true")
    config.reset_settings()
    mine, theirs = cards.scoped("a"), cards.scoped("b")
    (one,), (two,) = _repos(mine, "acme/one"), _repos(theirs, "acme/one")
    card = _card(
        mine,
        "mine",
        correlation_key=f"af-{B1}",
        repository_id=one,
        stage_runs={"code": _build(B2, history=[_build(B1)])},
    )
    items.scoped("b").upsert_from_event(_event("e", "aifactory", B2, correlation_key=f"af-{B2}"))
    assert _read(client, card) == _miss(card.card_key, one)  # their row is not mine to read

    items.scoped("a").upsert_from_event(_event("f", "aifactory", B2, correlation_key="mine#1"))
    assert _read(client, card)["aifactory"]["task_id"] == B2
    _card(
        theirs,
        "theirs",
        correlation_key="x",
        repository_id=two,
        stage_runs={"code": _build(B2)},
    )
    assert _read(client, card) == _miss(card.card_key, one)  # both tenants recorded it


# ── unchanged answers, and totals ─────────────────────────────────────────────


def test_a_card_with_one_run_gets_todays_answer(client, items, cards, repo):
    card = _card(
        cards,
        "one run",
        correlation_key=OLD,
        repository_id=repo,
        stage_runs={"plan": _plan(OLD)},
    )
    _card(cards, "same repository", correlation_key=OLD, repository_id=repo)
    items.upsert_from_event(_event("e", "pfactory", OLD, correlation_key=OLD))
    items.upsert_from_event(_event("n", "tfactory", "nobody", minute=1, correlation_key=OLD))
    view = _read(client, card)
    assert view["filtered"] is False
    stored = items.get(OLD).model_dump(mode="json")
    assert {k: view[k] for k in stored} == stored


def test_totals_count_each_run_once(client, items, built_twice):
    def usage(cost: float) -> TokenUsage:
        return TokenUsage(input_tokens=1, output_tokens=1, cost_usd=cost)

    items.upsert_from_event(
        _event("a", "aifactory", B1, correlation_key=f"af-{B1}", usage=usage(1))
    )
    items.upsert_from_event(
        _event("b", "aifactory", B2, minute=1, correlation_key=f"af-{B2}", usage=usage(2))
    )
    rid = built_twice.repository_id
    two_runs = _mcp(client, "cfactory_get_rollups", repository_id=rid)
    assert (two_runs["total_work_items"], two_runs["total_events"]) == (2, 2)
    assert two_runs["cost"] == 3

    # The second build again, on the row its results moved to.
    items.upsert_from_event(
        _event("c", "aifactory", B2, minute=2, correlation_key="acme/one#7", usage=usage(2))
    )
    copied = _mcp(client, "cfactory_get_rollups", repository_id=rid)
    assert (copied["total_work_items"], copied["cost"]) == (2, 3)


def test_anomalies_name_a_failure_of_the_new_run(client, items, built_twice):
    items.upsert_from_event(
        _event("b", "aifactory", B2, status="failed", correlation_key=f"af-{B2}")
    )
    found = _mcp(client, "cfactory_get_anomalies", repository_id=built_twice.repository_id)
    assert found["count"] >= 1
    assert "failed" in str(found["anomalies"])

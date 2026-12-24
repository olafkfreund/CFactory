"""TFactory#1718 O5: a late event from an older attempt does not replace a newer result."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cfactory.models import CompletionEvent, Service

T0 = datetime(2026, 6, 4, 15, 0, tzinfo=UTC)


def _event(  # noqa: PLR0913
    status, at, *, event_id, task="spec-1", project="p1", service=Service.TFACTORY, **extra
):
    return CompletionEvent(
        **extra,
        id=event_id,
        correlation_key="142",
        service=service,
        task_id=task,
        project_id=project,
        status=status,
        time=at,
    )


def _ingest(store, *events):
    return [store.upsert_from_event(event)[1] for event in events]


def test_late_older_attempt_is_recorded_but_does_not_replace_the_result(store):
    newer = _event("triaged", T0 + timedelta(hours=1), event_id="attempt-2")
    older = _event("triage_failed", T0, event_id="attempt-1")

    assert _ingest(store, newer, older) == [True, False]

    item = store.get("142")
    assert item.tfactory.status == "triaged"
    # In time order, so the last entry is still the newest.
    assert [e.id for e in item.timeline] == ["attempt-1", "attempt-2"]
    assert _ingest(store, older) == [False]  # a re-delivery is still deduped
    assert len(store.get("142").timeline) == 2


def test_late_older_attempt_answers_duplicate_on_the_api(client):
    def post(event):
        return client.post("/api/events", json=event.model_dump(mode="json")).json()

    post(_event("triaged", T0 + timedelta(hours=1), event_id="attempt-2"))
    assert post(_event("triage_failed", T0, event_id="attempt-1"))["status"] == "duplicate"


@pytest.mark.parametrize(
    "late",
    [
        pytest.param({"at": T0 + timedelta(hours=2)}, id="newer-attempt"),
        pytest.param({"at": T0 + timedelta(hours=1)}, id="same-time"),
        pytest.param({"at": None}, id="no-time"),
        pytest.param({"event_id": None}, id="no-id"),
        pytest.param({"task": "spec-2"}, id="other-task"),
        pytest.param({"project": "p2"}, id="other-project"),
        pytest.param({"service": Service.AIFACTORY}, id="other-service"),
    ],
)
def test_events_outside_the_rule_apply_as_before(store, late):
    args = {"status": "triage_failed", "at": T0, "event_id": "second"} | late
    _ingest(store, _event("triaged", T0 + timedelta(hours=1), event_id="first"))

    assert _ingest(store, _event(**args)) == [True]
    assert getattr(store.get("142"), args.get("service", Service.TFACTORY).value).status == (
        "triage_failed"
    )


def test_a_stored_time_in_the_future_blocks_nothing(store):
    _ingest(store, _event("triaged", datetime(9999, 1, 1, tzinfo=UTC), event_id="forged"))

    assert _ingest(store, _event("triage_failed", datetime.now(UTC), event_id="real")) == [True]
    assert store.get("142").tfactory.status == "triage_failed"


_WORKER = {"worker": {"worker_id": "w1"}}


@pytest.mark.parametrize(
    ("stored", "late"),
    [
        pytest.param({"event_id": None}, {}, id="stored-without-id"),
        pytest.param({"phase": "worker", **_WORKER}, {}, id="stored-worker"),
        pytest.param({"service": Service.AIFACTORY}, {}, id="stored-other-service"),
        pytest.param({}, {"phase": "worker", **_WORKER}, id="incoming-worker"),
        pytest.param({}, {"phase": "worker_progress", **_WORKER}, id="incoming-heartbeat"),
        pytest.param(
            {"service": Service.AIFACTORY}, {"service": Service.AIFACTORY}, id="not-tfactory"
        ),
    ],
)
def test_worker_idless_and_other_service_events_are_not_ordered(store, stored, late):
    _ingest(store, _event("triaged", T0 + timedelta(hours=1), **{"event_id": "first"} | stored))

    assert _ingest(store, _event("triage_failed", T0, **{"event_id": "second"} | late)) == [True]


def test_an_incoming_event_without_a_time_is_applied(client, store):
    """Its stamp is arrival time, which a sender's clock can be ahead of."""
    ahead = datetime.now(UTC) + timedelta(minutes=2)
    store.upsert_from_event(_event("triaged", ahead, event_id="timed"))
    raw = {"id": "untimed", "correlation_key": "142", "service": "tfactory"}
    raw |= {"task_id": "spec-1", "project_id": "p1", "status": "triage_failed"}

    assert client.post("/api/events", json=raw).json()["status"] == "accepted"


def test_a_stored_event_without_a_time_blocks_nothing(store):
    _ingest(store, _event("triaged", None, event_id="untimed"))
    earlier = datetime.now(UTC) - timedelta(minutes=2)

    assert _ingest(store, _event("triage_failed", earlier, event_id="timed")) == [True]
    # The stored mark stays internal.
    assert "untimed" not in store.get("142").model_dump(mode="json")["timeline"][0]


def test_updated_at_alone_still_orders(store):
    _ingest(store, _event("triaged", T0 + timedelta(hours=1), event_id="first"))

    older = _event("triage_failed", None, event_id="second", updated_at=T0)
    assert _ingest(store, older) == [False]


def test_a_late_event_leaves_updated_at_alone(store):
    """It changes no slice, so it must not restart the stall clock (#105)."""
    _ingest(store, _event("triaged", T0 + timedelta(hours=1), event_id="attempt-2"))
    before = store.get("142").updated_at

    _ingest(store, _event("triage_failed", T0, event_id="attempt-1"))
    assert store.get("142").updated_at == before


def test_the_card_write_is_repeated_a_bounded_number_of_times(store):
    item = store.upsert_from_event(_event("s0", T0, event_id="0"))[0]
    seen = []

    def apply(current):
        seen.append(current.tfactory.status)
        n = len(seen)
        store.upsert_from_event(_event(f"s{n}", T0 + timedelta(minutes=n), event_id=str(n)))

    assert store.apply_latest(item, apply).tfactory.status == "s3"
    assert seen == ["s0", "s1", "s2"]


def test_the_card_is_written_again_when_only_the_timeline_changed(store):
    first, middle, last = (
        _event(status, T0 + timedelta(minutes=n), event_id=str(n), task=task)
        for n, (status, task) in enumerate(
            [("triage_failed", "spec-1"), ("triaged", "spec-1"), ("triage_failed", "spec-2")]
        )
    )
    item = store.upsert_from_event(first)[0]
    sizes = []

    def apply(current):
        if not sizes:
            _ingest(store, middle, last)
        sizes.append(len(current.timeline))

    store.apply_latest(item, apply)
    assert sizes == [1, 3]


def test_a_vanished_item_ends_the_card_write(store, monkeypatch):
    item = store.upsert_from_event(_event("triaged", T0, event_id="0"))[0]
    monkeypatch.setattr(store, "get", lambda _key: None)

    assert store.apply_latest(item, lambda _item: None) is item

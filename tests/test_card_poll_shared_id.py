"""#694: a TFactory task id shared by two projects settles each card from its own."""

# ruff: noqa: F811 — pytest fixtures imported from the stage-action tests

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from cfactory import card_intake
from cfactory.adapters.tfactory import TFactoryAdapter
from cfactory.config import Settings
from test_card_poll_settle import (  # noqa: F401 — fixtures
    TF_PROJECT,
    _dispatched,
    _later,
    _no_grace,
    _status,
)
from test_card_stage_actions import _restore_keystore, cards  # noqa: F401 — fixtures


def _rows(*rows, **extra):
    """A TFactory list holding task ``task-7`` once per ``(project, status)``."""
    adapter = TFactoryAdapter("http://upstream.invalid")
    at = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    adapter._get_json = lambda _path: [
        {"spec_id": "task-7", "project_id": p, "status": s, "updated_at": at, **extra}
        for p, s in rows
    ]
    return adapter.list_items()


def _poll(cards, items):
    card_intake.apply_polled(cards, items, settings=Settings(multi_tenant=True))


def _sent(store, project, **extra):
    return _dispatched(store, "test", card_key="task-7", upstream_project=project, **extra)


@pytest.mark.parametrize("extra", [{}, {"correlation_key": "k"}])
def test_another_projects_same_id_does_not_drop_the_result(cards, extra):
    _sent(cards, TF_PROJECT)

    _poll(cards, _rows(("tf-q", "failed"), (TF_PROJECT, "completed"), **extra))

    assert _status(cards, "task-7", "test") == "done"


def test_an_ambiguous_listing_names_no_project_in_the_work_item():
    items = _rows(("tf-q", "failed"), (TF_PROJECT, "completed"), correlation_key="k")

    assert [i.listed_project for i in items] == ["tf-q", TF_PROJECT]
    assert [i.to_state().extra for i in items] == [{}, {}]


def test_two_tenants_with_one_id_in_two_projects_each_get_their_own(cards):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _sent(stores[0], TF_PROJECT)
    _sent(stores[1], "tf-q")

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert [_status(s, "task-7", "test") for s in stores] == ["done", "failed"]


@pytest.mark.parametrize(
    "other",
    [TF_PROJECT, None],  # the same project, or one nobody recorded: it could own the row
)
def test_a_row_two_cards_could_own_settles_neither(cards, other):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _sent(stores[0], TF_PROJECT)
    _sent(stores[1], other)

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert [_status(s, "task-7", "test") for s in stores] == ["dispatched", "dispatched"]


@pytest.mark.parametrize("project", ["tf-other", None])
def test_a_card_with_no_row_of_its_own_project_waits(cards, project):
    _sent(cards, project)

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert _status(cards, "task-7", "test") == "dispatched"


def _earlier(project):
    return [{"run_id": "r0", "dispatched_at": "2026-01-01T00:00:00+00:00", **project}]


def test_an_earlier_attempt_elsewhere_still_claims_its_project(cards):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _sent(stores[0], TF_PROJECT)
    _sent(stores[1], "tf-q", history=_earlier({"upstream_project": TF_PROJECT}))

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert [_status(s, "task-7", "test") for s in stores] == ["dispatched", "failed"]


def test_a_cards_own_earlier_attempts_do_not_block_it(cards):
    _sent(cards, TF_PROJECT, history=_earlier({}))

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert _status(cards, "task-7", "test") == "done"


def test_a_refused_earlier_send_claims_nothing(cards):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _sent(stores[0], TF_PROJECT)
    _sent(stores[1], "tf-q", history=[{"run_id": "r0", "status": "failed"}])

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert [_status(s, "task-7", "test") for s in stores] == ["done", "failed"]


@pytest.mark.parametrize("status", ["queued", "stopped"])
def test_a_card_that_never_sent_its_test_does_not_block(cards, status):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _sent(stores[0], TF_PROJECT)
    _sent(stores[1], None, status=status, dispatched_at=None)

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert _status(stores[0], "task-7", "test") == "done"


@pytest.mark.parametrize(
    "extra",
    [
        {"claimed_at": "2026-01-01T00:00:00+00:00"},  # the send may be in flight
        {"history": [{"run_id": "r0", "status": "failed"}]},  # it may have arrived
    ],
)
def test_a_queued_test_that_may_have_been_sent_still_blocks(cards, extra):
    stores = [cards.scoped("a"), cards.scoped("b")]
    _sent(stores[0], TF_PROJECT)
    _sent(stores[1], None, status="queued", dispatched_at=None, **extra)

    _poll(cards, _rows((TF_PROJECT, "completed"), ("tf-q", "failed")))

    assert _status(stores[0], "task-7", "test") == "dispatched"

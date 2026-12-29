"""#764: a planned card is built from its approved plan, or not at all."""

# ruff: noqa: F811 — pytest fixtures imported from the card tests

from __future__ import annotations

import pytest
from cards_harness import CONTRACT, Upstream
from cfactory.card_intake import AIFACTORY_INTAKE_ENDPOINT
from test_card_stage_actions import (  # noqa: F401 — fixtures
    _card,
    _entry,
    _restore_keystore,
    act,
    audit,
    cards,
    client,
    complete,
    items,
)

READ = "/api/plan/sessions/task-7/emit-contract"


@pytest.fixture
def upstream():
    return Upstream()


def _result(**result) -> dict:
    return {"status": "approved", "contract_result": {"ok": True, "contract": CONTRACT, **result}}


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((500, {"error": "boom"}), "did not give it"),
        ((200, {**_result(), "status": "processed"}), "not approved"),
        ((200, {"status": "approved", "contract_result": None}), "not complete"),
        ((200, _result(ok=False)), "not complete"),
        ((200, _result(contract={"feature": "unsigned"})), "not signed"),
    ],
)
def test_without_the_approved_plan_nothing_is_built(client, cards, upstream, answer, why):
    key = _card(client, tier="hard")["card_key"]
    act(client, key, "run")
    upstream.overrides[READ] = answer

    complete(client, "pfactory", "ev-1")

    assert AIFACTORY_INTAKE_ENDPOINT not in upstream.paths
    assert cards.get(key).status == "blocked"
    assert why in _entry(cards, key, "code")["detail"]

    del upstream.overrides[READ]
    act(client, key, "run")
    assert upstream.payload_for(AIFACTORY_INTAKE_ENDPOINT)["contract"] == CONTRACT


def test_a_card_that_was_never_planned_is_built_from_its_text(client, upstream):
    key = _card(client, tier="medium")["card_key"]
    act(client, key, "code")

    assert upstream.contract_reads == []
    assert "contract" not in upstream.payload_for(AIFACTORY_INTAKE_ENDPOINT)

"""The access limit counts from when the grants were read (#665)."""

from __future__ import annotations

import pytest
from cfactory import config, grants, visibility
from test_visibility import env, make_env  # noqa: F401 — fixtures
from test_visibility_sockets import _connect, _push, _viewer, _workitem, clock  # noqa: F401


def _stalls(monkeypatch, clock, target, name, *seconds):
    """Each call of ``target.name`` takes the next of ``seconds`` on the fake clock."""
    original, left = getattr(target, name), list(seconds)

    def slow(*args):
        out = original(*args)
        clock.now += left.pop(0) if left else 0
        return out

    monkeypatch.setattr(target, name, slow)


@pytest.mark.parametrize(
    ("age", "stalls"),
    [(59.5, (0.6,)), (30, (2, 40))],  # a quick first pass; a slow second pass
)
def test_a_push_is_not_sent_on_grants_past_their_limit(env, clock, monkeypatch, age, stalls):
    env.items()
    (alice,) = _connect(env, "alice")
    _push(_workitem(env, "alpha-1"))  # reads the grants
    env.people["alice"] = (False, {})
    clock.now += age
    _stalls(monkeypatch, clock, visibility, "_render_all", *stalls)
    _push(_workitem(env, "alpha-1"))
    assert len(alice.got) == 1


# the batch itself runs out; the second judgement reuses cached grants that then run out
@pytest.mark.parametrize(("age", "stalls"), [(59.5, (0.6,)), (58.5, (1.2, 0.5))])
def test_a_push_whose_decision_ran_out_is_judged_again_and_sent(
    env, clock, monkeypatch, age, stalls
):
    env.items()
    (alice,) = _connect(env, "alice")
    _push(_workitem(env, "alpha-1"))  # reads the grants
    clock.now += age
    _stalls(monkeypatch, clock, visibility, "_render_all", *stalls)
    _push(_workitem(env, "alpha-1"))
    assert len(alice.got) == 2


def test_the_limit_counts_from_when_the_grants_read_began(env, clock, monkeypatch):
    _stalls(monkeypatch, clock, grants._GrantsAdapter, "fetch", 4)
    started = clock.now
    read = grants.fetch_grants(
        config.get_settings(), "default", "alice@example.com", transport=env.transport
    )
    assert read.expires == started + 60


def test_a_console_frame_is_not_authorised_past_the_grants_limit(env, clock, monkeypatch):
    env.items()
    gate = visibility.ConsoleGate(_viewer(env, "alice"), "alpha-1")
    assert gate.allowed("t-alpha-1")
    clock.now += 59.5
    env.people["alice"] = (False, {})
    gate._fresh_until = clock.now + 5  # the item is fresh; only the grants are old
    _stalls(monkeypatch, clock, visibility, "project_of", 1)
    assert not gate.allowed("t-alpha-1")


@pytest.mark.parametrize(("stalls", "allowed"), [((6,), True), ((6, 6), False)])
def test_a_console_item_lookup_slower_than_its_limit_is_redone_once(
    env, clock, monkeypatch, stalls, allowed
):
    env.items()
    gate = visibility.ConsoleGate(_viewer(env, "alice"), "alpha-1")
    assert gate.allowed("t-alpha-1")
    clock.now += 6  # the kept item is aged
    _stalls(monkeypatch, clock, gate, "_load", *stalls)
    assert (gate.allowed("t-alpha-1") is not None) is allowed

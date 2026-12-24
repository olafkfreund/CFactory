---
status: approved
issue: 665
intent: intent/2026-12-23-665-access-limit-timing.md
---

# Spec: the access limit counts from when the grants were read

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. A grants read carries its own deadline. `grants.Grants.expires` is
   `monotonic()` taken before the request, plus `_TTL`. The cache serves the
   entry only until then. `access.CardAccess.expires` carries it on.
2. `visibility.filter_for` returns, per viewer, `(payload, expires)` or `None`.
3. `ws.ConnectionManager._deliver` judges a viewer again when the batch decision
   is older than `_DECISION_SECONDS`, and once more if the decision it holds is
   past `expires` (a cached grants entry can run out during rendering). It sends
   only while `monotonic() < expires`. This replaces `_RETRY_SECONDS`, which timed the
   second pass and not the grants.
4. `visibility.ConsoleGate.allowed` accepts a verdict only while
   `monotonic()` is before the grants deadline and, for a restricted caller,
   before the item's `_fresh_until`. A verdict that expired while it was being
   made is made once more. If that one expires too, the console closes. It
   returns the deadline, or `None` for a refusal.
5. `live_agent_proxy` checks that deadline on the event loop, just before the
   send. A deadline that passed on the way back from the worker thread is asked
   for once more; a second one closes the console.

HTTP reads are unchanged, except that a cached grants entry now ends a few
milliseconds to 5 s earlier (the duration of the read).

## Alternatives rejected

- Lower `_TTL` or `_RETRY_SECONDS`: narrows the window, does not close it.
- Time the limit in `ws.py` from before filtering: cached grants can already be
  almost 60 s old at that point.
- Close the console on the first slow lookup: one slow read would disconnect a
  person who still has the role.
- Loop until a decision is fresh: unbounded when the store is slow.
- Leave the gate returning a bool: a frame could be sent after its deadline, in
  the time it takes to get back from the worker thread.
- Close the console as soon as the returned deadline has passed: frames are
  frequent, so this would disconnect people who keep their role.

## Risks

- A store that stays slow: pushes that take longer than the grants have left are
  dropped, and a console whose item lookup takes over 5 s twice closes. Both are
  fail closed. The client gets the next push, or reconnects.
- A push may now be judged three times (batch, stale, expired) instead of twice.
  `test_the_second_pass_is_bounded_by_the_grants_ttl` is updated to say so.
- #661 adds `broadcast_item` to `ws.py` and a check in `routes_live_agents.py`.
  It does not touch `live_agent_proxy.py`. #661 merges first. This change was checked to apply on top of its patch.

## Verification

With the fake clock, no sleeping. In `tests/test_access_limit.py` unless noted.

- O1: `test_a_push_is_not_sent_on_grants_past_their_limit`,
  `test_a_push_whose_decision_ran_out_is_judged_again_and_sent`
- O2: `test_a_console_frame_is_not_authorised_past_the_grants_limit`,
  `test_a_console_item_lookup_slower_than_its_limit_is_redone_once`,
  `test_a_frame_is_never_sent_on_an_answer_that_has_run_out`
  (`tests/test_live_agent_proxy.py`)
- O3: `test_the_limit_counts_from_when_the_grants_read_began`

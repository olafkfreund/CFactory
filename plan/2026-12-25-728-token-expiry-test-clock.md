---
status: approved
issue: 728
author: olafkfreund
tiers:
  1: "light - one test in one file, with an existing check"
reviewers:
  - agy (plan)   # second provider checks the diagnosis of the timing window
  - agy (diff)   # independent check that the test still proves the close on expiry
files:
  - tests/test_visibility_sockets.py
  - plan/2026-12-25-728-token-expiry-test-clock.md
dependencies: []
---

# Plan: the token-expiry socket test stops depending on the runner's speed

CFactory, branch off `dev`. The PR says `Closes #728`.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

`test_the_socket_closes_when_the_token_expires` (`tests/test_visibility_sockets.py:320`)
mints a token with `exp = int(time.time()) + 3`, so it lives 2 to 3 real
seconds. Everything up to the snapshot must happen inside that time.

- Slow before the upgrade: the token no longer verifies, the upgrade is refused,
  and the test fails at line 323 (the failure in the issue).
- Slow between the upgrade and the snapshot: the viewer is expired, no snapshot
  is sent, and the test fails at line 324.

The product is right in both cases: an expired token gets nothing
(`ws.py:129-133` drops the send, `visibility.py:181-186` judges the expiry,
`routes_ws.py:65-72` closes the socket). Only the test is wrong.

## Proposed outcome

- **O1.** The test passes with any delay up to the token's 300 s life before the
  upgrade, and with any delay before the snapshot send.
- **O2.** It still proves that the socket delivers the snapshot and then closes
  with 1008 because of the token's `exp`.

## Design

Control the clock. The token gets a normal life (300 s), so it still verifies on
a slow runner. For this test only, `visibility.time` is replaced by an
object whose `time()` is fixed at `exp - 0.2`. The socket then always has 0.2 s
left: the viewer is never expired when the snapshot is sent, and
`asyncio.wait_for` in the route always ends after 0.2 s. `monotonic` stays real.
Only that module's name is replaced, so JWT verification and asyncio keep the
real clock. No product change.

Rejected:

- A longer expiry (say 30 s): still a race, and the test waits that long.
- Shortening the expiry after the socket connects: the route reads
  `seconds_left()` once, so a later change does not wake it.
- Patching `Viewer.seconds_left`: the test would no longer use the token's `exp`.

Risk: if `visibility.py` stops reading the clock through `time.time()`, the
socket keeps its full 300 s. The test then still passes, after about 300 s
(299.84 s in a trial). CI stays green (job limit 30 minutes) and only gets
slower. Accepted: the test still proves the close on the token's `exp`.

No guide, API description or changelog changes: no behaviour changes.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 passes on a slow runner | the test with 3.1 s injected before the upgrade and before the snapshot (throwaway harness, step 1) | pre-merge |
| O1 passes under load | the test repeated on one busy core (step 1), result in Evidence | pre-merge |
| O2 still closes with 1008 on the token's `exp` | the test's own assertions | pre-merge |

## Steps

Run tests from the repo root with a temporary `HOME` and
`-o "pythonpath=apps/backend tests"`.

1. `tests/test_visibility_sockets.py:320-328`: take `monkeypatch`; set
   `expires = int(time.time()) + 300`; set `visibility.time` to
   `SimpleNamespace(time=lambda: expires - 0.2, monotonic=time.monotonic)`;
   pass `exp=expires` to `headers`. Import `SimpleNamespace` from `types`.
   The assertions stay. → verify by
   `python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_visibility_sockets.py`.
   To show O1, wrap `env.client.websocket_connect`, then `get_manager().send`,
   with `time.sleep(3.1)` and call the test: both fail before this step
   (lines 323 and 324) and pass after it. The harness is not committed.
   Load proof: repeat the test 20 times per run (throwaway parametrize, not
   committed), in several parallel runs all pinned with `taskset -c 0`. All
   pass. Record the result in Evidence.
   Deps: none
   Traps: `-o pythonpath` needs both `apps/backend` and `tests`; no xdist.
   Patch `visibility.time`, not `visibility.time.time`, which is the global module.
   Skills: none

## Post-merge

1. None.

## Tests

`python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_access_limit.py
tests/test_visibility.py tests/test_visibility_routes.py tests/test_visibility_sockets.py
tests/test_live_agent_proxy.py` → all pass.

## Rollback

Revert the commit. Test code only.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_slow_runner_728.py` (3.1 s added before the upgrade, and before the snapshot) on dev → 2 failed
- 1: `pytest tests/test_slow_runner_728.py` → 2 passed
- 1: `taskset -c 7 pytest tests/test_repeat_728.py`, three at once on one core → 20 passed each
- 1: `pytest tests/test_access_limit.py tests/test_visibility.py tests/test_visibility_routes.py tests/test_visibility_sockets.py tests/test_live_agent_proxy.py` → 146 passed
- O1: `pytest tests/test_slow_runner_728.py` → 2 passed
- O2: `pytest tests/test_visibility_sockets.py` → passed within the 146

## Review triage

- Three reviewers, minor: the risk note said such a change would show in CI.
  Confirmed and reworded. Not added: a check that makes the slow pass fail.
- One reviewer, minor: the citation missed `ws.py`. Confirmed and added.

- agy-plan r1: 0 findings
- agy-diff r1: 1 finding
- agy-diff r1 F1 Evidence names four files where Tests names five => fixed (plan/2026-12-25-728-token-expiry-test-clock.md)

---
status: approved
issue: 665
spec: spec/2026-12-23-665-access-limit-timing.md
tiers:
  1: "heavy — security: how old an authorisation may be when a live push is sent"
  2: "heavy — security: the same limit on console frames"
  3: "light — one paragraph in a guide"
reviewers:
  - agy (plan)   # second provider on an authorisation timing change
  - agy (diff)   # independent check that no send path skips the deadline
files:
  - apps/backend/cfactory/grants.py
  - apps/backend/cfactory/access.py
  - apps/backend/cfactory/visibility.py
  - apps/backend/cfactory/ws.py
  - apps/backend/cfactory/live_agent_proxy.py
  - tests/test_access_limit.py
  - tests/test_live_agent_proxy.py
  - tests/test_visibility_sockets.py
  - docs/guides/token-gated-api.md
  - intent/2026-12-23-665-access-limit-timing.md
  - spec/2026-12-23-665-access-limit-timing.md
  - plan/2026-12-23-665-access-limit-timing.md
dependencies: []
---

# Plan: the access limit counts from when the grants were read

CFactory, branch off `dev`. The PR says `Closes #665`.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23.

- A grants read expires 60 s after the request began. The deadline travels with
  the grants (`Grants.expires`, then `CardAccess.expires`).
- A push is judged again when its decision is over 1 s old, and once more when
  the decision it holds is past the deadline. It is sent only before the
  deadline. `_RETRY_SECONDS` is removed.
- The console gate judges an expired verdict once more, then closes. Its item
  limit stays 5 s, counted from before the lookup.
- The console gate returns its deadline. The proxy checks it just before the
  send and asks once more if it has passed.
- No new setting, dependency or table. No `verify/ledger.tsv` row covers these
  files, so no model run is needed.
- Merge order: #661 first, then this. The code hunks do not overlap; `ws.py`
  applies with a line offset. #661 does not touch `live_agent_proxy.py`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No live push is sent on grants read more than 60 s before the send | test_a_push_is_not_sent_on_grants_past_their_limit | pre-merge |
| O2 No console frame is sent on grants older than 60 s or an item lookup older than 5 s | test_a_console_frame_is_not_authorised_past_the_grants_limit, test_a_console_item_lookup_slower_than_its_limit_is_redone_once, test_a_frame_is_never_sent_on_an_answer_that_has_run_out | pre-merge |
| O3 The 60 s are counted from when the grants read began | test_the_limit_counts_from_when_the_grants_read_began | pre-merge |

## Steps

Run tests with `pytest -o "pythonpath=apps/backend tests"` and a temporary
`HOME`. The
tests use the `clock` fixture of `tests/test_visibility_sockets.py`; no sleeping.

1. Carry the deadline and check it on the push path. Add
   `tests/test_access_limit.py` first and see it fail.
   - `tests/test_access_limit.py` (new). A helper `_stalls(monkeypatch, clock,
     target, name, *seconds)` wraps `target.name` so each call moves the clock.
     Test `..._push_...`, parametrised `(59.5, (0.6,))` and `(30, (2, 40))`:
     connect alice, push once (reads the grants), remove her role, age the clock,
     stall `visibility._render_all`, push; she has one message.
     Test `..._grants_read_began`: stall `grants._GrantsAdapter.fetch` 4 s;
     `fetch_grants(...).expires` is the start plus 60.
     Test `..._ran_out_is_judged_again_and_sent`, `(59.5, (0.6,))` and
     `(58.5, (1.2, 0.5))`: alice keeps her role and gets the second push.
   - `tests/test_visibility_sockets.py`,
     `test_the_second_pass_is_bounded_by_the_grants_ttl`: the 120 s case now
     makes 3 passes (still nothing sent), the 30 s case 2.
   - `apps/backend/cfactory/grants.py`: import `replace` and `math.inf`.
     `Grants` gets `expires: float = inf`. `_CacheEntry` drops `expires`; the
     cache test is `monotonic() < entry.grants.expires`. In `fetch_grants` take
     `started = monotonic()` before the request and store
     `replace(adapter.fetch(org_id, email), expires=started + _TTL)`.
   - `apps/backend/cfactory/access.py`: `CardAccess` gets
     `expires: float = inf`; `access_for` passes `grants.expires`.
   - `apps/backend/cfactory/visibility.py`: `Viewer.filter_batch` and
     `filter_for` return `list[tuple[dict[str, Any], float] | None]`. `filter_for` pairs
     each non-None payload with that viewer's `access.expires`.
   - `apps/backend/cfactory/ws.py`: the `Viewer` protocol follows. Delete
     `_RETRY_SECONDS`. In `_deliver`:

     ```python
     decision = batched
     if time.monotonic() - decided > _DECISION_SECONDS:
         decision = (await viewer.filter_batch([viewer], message, progress))[0]
     # One that outlived its grants (cached ones can) is made once more.
     if decision is not None and time.monotonic() >= decision[1]:
         decision = (await viewer.filter_batch([viewer], message, progress))[0]
     if decision is not None and time.monotonic() < decision[1] and not viewer.expired:
         await self._send_one(ws, decision[0])
     ```

   Verify: `pytest tests/test_access_limit.py tests/test_visibility_sockets.py
   tests/test_ws_broadcast.py -k "not console"` passes.
   Deps: none
   Traps: every filtered send goes through `_deliver`, including the snapshot on
   connect; keep it that way.
   Skills: none
2. `apps/backend/cfactory/visibility.py`, `ConsoleGate.allowed`, now returns
   `float | None`:

   ```python
   try:
       for _ in range(2):
           access = access_for(viewer.settings, viewer.identity, viewer.transport)
           if access.restricted and time.monotonic() >= self._fresh_until:
               started = time.monotonic()
               self._item = self._load()
               self._fresh_until = started + _ITEM_TTL_SECONDS
           limit, verdict = access.expires, True
           if access.restricted:
               limit = min(limit, self._fresh_until)
               reports, table = self._item
               writer = writer_id("aifactory", spec_id)
               verdict = writer in reports and access.project_visible(
                   project_of(with_report(reports, writer, repo), table)
               )
           if time.monotonic() < limit:
               return limit if verdict else None
   except Exception as exc:  # noqa: BLE001 — any doubt closes the console
       logger.warning("live agent: access check failed (%s)", type(exc).__name__)
   return None
   ```

   The old second `access_for` after `_load` goes: the loop covers it.

   `apps/backend/cfactory/live_agent_proxy.py`: `Permitted` and `allowed` return
   `float | None`. The connect check is
   `not await _still_permitted(permitted)`, so an answer that has run out never dials upstream. The frame
   pump calls a new helper, then checks the token deadline as before:

   ```python
   async def _still_permitted(permitted: Permitted) -> bool:
       for _ in range(2):
           limit = await permitted()
           if limit is None:
               return False
           if time.monotonic() < limit:
               return True
       return False
   ```

   `tests/test_live_agent_proxy.py`: the fake in
   `test_each_frame_asks_again_...` answers `inf` then `None`. Add
   `test_a_frame_is_never_sent_on_an_answer_that_has_run_out`: answers past,
   `inf`, past, past give one frame, then close 4404.

   Tests in `tests/test_access_limit.py`: a verdict on grants aged 59.5 s with a
   1 s stall in `visibility.project_of` is refused after the role is removed; an
   aged item with one 6 s `_load` is allowed, with two is refused.
   Verify: `pytest tests/test_access_limit.py tests/test_visibility_sockets.py
   tests/test_live_agent_proxy.py` passes.
   Deps: 1
   Traps: none
   Skills: none
3. `docs/guides/token-gated-api.md`, section "Work items, live pushes and
   consoles", after the paragraph on browser sockets, add:

   > Grants are cached for at most 60 seconds, counted from when the read from
   > AIFactory began. No live push or console frame is sent on an older read: the
   > caller is judged again, and if that decision has also expired the push is
   > dropped or the console closes. A console also closes when the item lookup
   > takes longer than its 5 seconds twice in a row.

   The repo has no changelog. No API shape changes.
   Verify: read the diff.
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

- `pytest tests` passes, apart from
  `test_run_refuses_cfactory_from_outside_the_snapshot`, which fails on plain
  `dev` in the sandbox.
- `ruff check` and `ruff format --check` on `apps/backend/cfactory`.
- `mypy --strict` on the five changed source files reports no new error (56
  before and after; CI blocks on this ratchet).
- After rebasing on #661, run the access limit, visibility, websocket, live agent
  and `tests/test_tenant_live.py` files again.

## Rollback

Revert the merge commit. No data, schema or setting changes.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_access_limit.py tests/test_live_agent_proxy.py tests/test_visibility_sockets.py` on the old code → 7 failed, 49 passed
- 1: `pytest tests` in four parts → 2252 passed, 1 skipped, 1 failed; that test (`test_run_refuses_cfactory_from_outside_the_snapshot`) also fails here on plain dev
- 1: `scripts/ratchet_lint.py`, ruff and mypy → PASSED
- 2 red: `pytest tests/test_live_agent_proxy.py tests/test_access_limit.py` on the old code → console cases failed
- 2: `pytest tests/test_live_agent_proxy.py tests/test_access_limit.py` → passed
- 3: docs/guides/token-gated-api.md
- O1: `pytest -k test_a_push_is_not_sent_on_grants_past_their_limit` → passed
- O2: `pytest -k test_a_console_frame_is_not_authorised_past_the_grants_limit` → passed
- O3: `pytest -k test_the_limit_counts_from_when_the_grants_read_began` → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 the connect check accepts an answer that has run out => fixed (ad7758c18e)
- agy-plan r1 F2 the expired test answer must be a truthy time => fixed (tests/test_live_agent_proxy.py)
- agy-plan r1 F3 the return type is not complete for strict mypy => fixed (ad7758c18e)
- agy-plan r1 F4 the merge order is already satisfied => rejected: only a remark, nothing to change
- agy-diff r1: 0 findings

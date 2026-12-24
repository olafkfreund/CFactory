---
status: approved
issue: 661
spec: spec/2026-12-23-661-tenant-live-updates.md
tiers:
  1: "heavy - tenant isolation of live pushes, reads and the agent console is access control"
reviewers:
  - agy (plan) # default plan review; the step is heavy
  - agy (diff) # a provider other than the implementer
files:
  - intent/2026-12-23-661-tenant-live-updates.md
  - spec/2026-12-23-661-tenant-live-updates.md
  - plan/2026-12-23-661-tenant-live-updates.md
  - apps/backend/cfactory/ws.py
  - apps/backend/cfactory/routes_events.py
  - apps/backend/cfactory/upstream_ws.py
  - apps/backend/cfactory/progress.py
  - apps/backend/cfactory/routes_workitems.py
  - apps/backend/cfactory/routes_live_agents.py
  - apps/backend/cfactory/routes_copilot.py
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/visibility.py
  - docs/guides/multi-tenant.md
  - tests/test_tenant_live.py # new
dependencies: []
---

# Plan: tenant-limited live updates (CFactory#661)

With `CFACTORY_MULTI_TENANT` on, live pushes (event, upstream feed, progress),
`GET /api/progress`, the live agent list and console, the copilot board and five
MCP reads are not limited to the caller's tenant.

## Approved design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- D1. The owner of a correlation key is the tenant of its `work_items` row. No
  row means nobody sees it (multi-tenant only).
- D2. Pushes go through a new `ConnectionManager.broadcast_item`. A progress
  push checks the same row and writer as the progress list.
- D3. The progress list filters by `LiveProgress.visible_in` and the live agent
  list by `store.reports(keys)`, both on the tenant-scoped store. The console
  socket closes 4404 when `store.get(key)` is None.
- D4. The copilot answers from the request's scoped store.
- D5. The MCP work item reads use `_scoped_items(ctx)`.
- D6. With the flag on, a browser key or an unsigned (`warn` mode) event cannot
  create a row: 403. Dev-open with no keys is a documented limit.
- Row lookups added inside async code run in the threadpool.
- Not covered, follow-up issue: `/api/audit`, `/api/audit/chain` and the
  `/api/refresh` counts stay fleet-wide.
- Flag off: behaviour is unchanged. A request with no `X-Tenant-Id` stays
  `default`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Pushes reach only the owner's clients | `tests/test_tenant_live.py -k "push and multi"` | pre-merge |
| O2 Live reads return only the caller's tenant | `tests/test_tenant_live.py -k "multi and (list or console or mcp or copilot or snapshot)"` | pre-merge |
| O3 A key with no row reaches nobody | `tests/test_tenant_live.py -k "multi and (poll_loop or progress_list or live_agent)"` | pre-merge |
| O4 Single-tenant unchanged | `tests/test_tenant_live.py -k single` and the whole suite | pre-merge |
| O5 Only a factory key creates an owner | `tests/test_tenant_live.py -k "claim and multi"` | pre-merge |

## Steps

1. Add `tests/test_tenant_live.py`, run the `red:` command, then make the change.
   All code paths are under `apps/backend/cfactory/`. "Flag" means
   `multi_tenant`.
   - `tests/test_tenant_live.py`: new. Two tenants, each path with the flag on
     and off. The key `no-row` is in the progress push, progress list, live
     agent list and console tests. The push test also has a record whose row was
     deleted and recreated by the other tenant, and a socket with no tenant.
   - `progress.py`: add `LiveProgress.visible_in(store) -> bool`. Read
     `store.version(correlation_key)`; None is False; else True only if `writer`
     is in its reports and `row` equals its created time.
   - `visibility.py`: delete `progress_visible`; its one caller there uses
     `progress.visible_in(store)`. Do not import `visibility.py` from `ws.py`:
     that is an import cycle.
   - `ws.py` (before `_deliver`): add
     `broadcast_item(store, correlation_key, message, multi_tenant, progress=None)`.
     Flag off: `broadcast(message, progress=progress)`. Flag on: for each
     `set(self._active.values()) - {None}`, take `view = store.scoped(tenant)`.
     The check is `view.get(correlation_key)` when `progress` is None, else
     `progress.visible_in(view)`. Run it with `run_in_threadpool`. If it passes,
     `broadcast(message, tenant=tenant, progress=progress)`.
   - `routes_events.py` `ingest_event`, `upstream_ws.py` `handle_message`,
     `progress.py` `_poll_loop`: their work item or progress `broadcast` becomes
     `broadcast_item` with the key and the flag. In `upstream_ws.py` drop the
     `tenant=tenant` argument of that one call; change nothing else there
     (#673 edits this file).
   - `routes_events.py` `ingest_event`: with the flag on, raise 403 "Factory key
     required" when `browser_key or unauthenticated` and
     `await run_in_threadpool(store.version, correlation_key)` is None, before
     the upsert.
   - `routes_workitems.py` `get_progress`: filter with `p.visible_in(store)` when
     `access.restricted` or the flag is on. Import `get_settings`, drop the
     `progress_visible` import.
   - `routes_live_agents.py` `get_live_agents`: with the flag on, keep agents
     whose key is in `store.reports([...])`. `live_agent_ws`: after
     authorization, with the flag on and
     `await run_in_threadpool(store.get, correlation_key)` None, accept and close
     `WS_NO_AGENT`, "no live agent for key". Import `WS_NO_AGENT`.
   - `routes_copilot.py` `copilot_ask`: `board = store` also when the flag is on.
   - `mcp.py`: `_tool_list_workitems` takes `ctx` (update the dispatch lambda).
     It and `_tool_get_workitem`, `_tool_get_timeline`, `_tool_get_rollups`,
     `_tool_get_anomalies` use `_scoped_items(ctx)` instead of `get_store()`.
     Tool schemas and reply shapes do not change.
   - `docs/guides/multi-tenant.md`: add "Live updates and live reads"; replace
     the "WebSocket fan-out is fleet-wide" ceiling with the no-row rule, the
     audit limit and the no-API-keys limit.

   red: on current dev with only the new test file added,
   `PYTHONPATH=apps/backend pytest -o pythonpath="apps/backend tests" -q tests/test_tenant_live.py`
   fails 12 of 24.

   Check: the same command passes 24. Then the whole suite, and `ruff check` and
   `ruff format --check` with `--config ruff.toml` on the changed files.
   `mypy --strict` counts on the changed files are no higher than on dev.

   Traps: use a temporary `HOME`.
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails on plain dev in
   the planning environment. No file under `covers` in `verify/ledger.tsv`
   changes, so no model re-run. The repo has no changelog, and no REST schema
   changes.

## Tests

`PYTHONPATH=apps/backend pytest -o pythonpath="apps/backend tests" -q tests/test_tenant_live.py`,
then `pytest -o pythonpath="apps/backend tests" -q tests`.

## Rollback

Revert the commit. No data or schema change.

## Deviations

## Evidence

- 1 red: `pytest tests/test_tenant_live.py` with only the test file added to dev → 12 failed, 12 passed
- 1: the whole suite, in three parts → 2243 passed, 1 skipped, 1 failed; the failure (`test_run_refuses_cfactory_from_outside_the_snapshot`) also happens on plain dev in this environment
- 1: `ruff check`, `ruff format --check`, both ratchets and `dump_api_contract.py --check` → passed
- 1: each guard removed alone on a copy → at least one test fails
- O1: `pytest tests/test_tenant_live.py -k "push and multi"` → 5 passed, 19 deselected
- O2: `pytest tests/test_tenant_live.py -k "multi and (list or console or mcp or copilot or snapshot)"` → 6 passed, 18 deselected
- O3: `pytest tests/test_tenant_live.py -k "multi and (poll_loop or progress_list or live_agent)"` → 4 passed, 20 deselected
- O4: `pytest tests/test_tenant_live.py -k "single"` → 12 passed, 12 deselected
- O5: `pytest tests/test_tenant_live.py -k "claim and multi"` → 2 passed, 22 deselected

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 Done when lists O5 before O4 => fixed (d11829e608)
- agy-plan r1 F2 the no-row proof misses the live agent list and the console => fixed (d11829e608)
- agy-plan r1 F3 a progress push does not check the row and writer => fixed (d11829e608)
- agy-plan r1 F4 database lookups in async routes belong in the threadpool => fixed (d11829e608)
- agy-diff r1: 2 findings
- agy-diff r1 F1 a test helper is never called => fixed (847acaa03c)
- agy-diff r1 F2 the older snapshot push does not skip a socket without a tenant => rejected: not reachable with multi-tenant on, and single-tenant mode needs that socket

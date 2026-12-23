---
status: draft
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
- D2. Pushes go through a new `ConnectionManager.broadcast_item`.
- D3. The progress list filters by `progress_visible` and the live agent list
  by `store.reports(keys)`, both on the tenant-scoped store; the console socket closes 4404 when `store.get(key)` is
  None.
- D4. The copilot answers from the request's scoped store.
- D5. The MCP work item reads use `_scoped_items(ctx)`.
- D6. With the flag on, a browser key or an unsigned (`warn` mode) event cannot
  create a row: 403. Dev-open with no keys is a documented limit.
- Out of scope, follow-up issue: `/api/audit`, `/api/audit/chain` and the
  `/api/refresh` counts stay fleet-wide.
- Flag off: behaviour is unchanged. A request with no `X-Tenant-Id` stays
  `default`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Pushes reach only the owner's clients | `tests/test_tenant_live.py -k "push and multi"` | pre-merge |
| O2 Live reads return only the caller's tenant | `tests/test_tenant_live.py -k "multi and (list or console or mcp or copilot or snapshot)"` | pre-merge |
| O3 A key with no row reaches nobody | `tests/test_tenant_live.py -k "multi and (poll_loop or progress_list)"` (the `no-row` key) | pre-merge |
| O5 Only a factory key creates an owner | `tests/test_tenant_live.py -k "claim and multi"` | pre-merge |
| O4 Single-tenant unchanged | `tests/test_tenant_live.py -k single` and the whole suite | pre-merge |

## Steps

1. Apply the change below. Line numbers are dev 38476b9. Check:
   `tests/test_tenant_live.py` passes (and its flag-on tests fail before the
   change), then the whole suite, `ruff check` and `ruff format --check`.
   All paths are under `apps/backend/cfactory/`.
   - `ws.py` (before `_deliver`): add
     `broadcast_item(store, correlation_key, message, multi_tenant, progress=None)`.
     Flag off: `broadcast(message, progress=progress)`. Flag on: for each
     `set(self._active.values()) - {None}`, if
     `run_in_threadpool(store.scoped(tenant).get, correlation_key)` is not None,
     `broadcast(message, tenant=tenant, progress=progress)`.
   - `routes_events.py:88`, `upstream_ws.py:154`, `progress.py:229`: call
     `broadcast_item` with the key and `multi_tenant`. In `upstream_ws.py` drop
     the `tenant=tenant` argument of that one call; change nothing else there
     (#673 edits this file).
   - `routes_workitems.py` `get_progress`: run the existing `progress_visible`
     filter when `access.restricted` or `multi_tenant`. Import `get_settings`.
   - `routes_events.py` `ingest_event`: with the flag on, raise 403 "Factory key
     required" when `browser_key or unauthenticated` and
     `store.version(correlation_key)` is None, before the upsert.
   - `routes_live_agents.py` `get_live_agents`: with the flag on, keep agents
     whose key is in `store.reports([...])`. `live_agent_ws`: after authorization, with
     the flag on and `store.get(correlation_key)` None, accept and close
     `WS_NO_AGENT`, "no live agent for key". Import `WS_NO_AGENT`.
   - `routes_copilot.py` `copilot_ask`: `board = store` also when the flag is on.
   - `mcp.py`: `_tool_list_workitems` takes `ctx` (update the dispatch lambda);
     it and `_tool_get_workitem`, `_tool_get_timeline`, `_tool_get_rollups`,
     `_tool_get_anomalies` use `_scoped_items(ctx)` instead of `get_store()`.
     Tool schemas and reply shapes do not change.
   - `docs/guides/multi-tenant.md`: add "Live updates and live reads"; replace
     the "WebSocket fan-out is fleet-wide" ceiling with the no-row rule.
   - `tests/test_tenant_live.py`: new, two tenants, one test per path.

   Traps: run tests with `-o pythonpath=apps/backend` and a temporary `HOME`.
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails on plain dev in
   the planning environment. No file under `covers` in `verify/ledger.tsv`
   changes, so no model re-run. The repo has no changelog, and no REST schema
   changes.

## Tests

`PYTHONPATH=apps/backend pytest -o pythonpath=apps/backend -q tests/test_tenant_live.py`,
then `pytest -o pythonpath=apps/backend -q tests`.

## Rollback

Revert the commit. No data or schema change.

## Deviations

## Evidence

## Review triage

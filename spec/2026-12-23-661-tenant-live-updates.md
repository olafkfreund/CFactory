---
status: approved
issue: 661
intent: intent/2026-12-23-661-tenant-live-updates.md
---

# Spec: tenant-limited live updates (CFactory#661)

## Design

- **D1. Owner.** The owner of anything keyed by a correlation key is the tenant
  of the `work_items` row with that key (the key is globally unique). No row
  means no owner.
- **D2. Pushes.** New `ConnectionManager.broadcast_item(store,
  correlation_key, message, multi_tenant, progress=None)`. Flag off: the same
  `broadcast` as today. Flag on: for each connected tenant, broadcast to it
  only if its scoped store may show it. For a work item that means
  `get(correlation_key)` finds the row. For a progress push it means
  `progress.visible_in(store)`, the same check as D3. The event route, the
  upstream feed handler and the poll loop's progress push use it.
  Project-grant filtering still runs inside `broadcast`. Decided by the manager
  on the owner's pre-approval of 2026-12-23.
- **D3. Reads with a scoped store.** With the flag on, `GET /api/progress`
  keeps records that pass `LiveProgress.visible_in` (the row is visible, is the
  one the record was taken from, and names its writer), so a deleted and
  recreated key does not show the old record. This replaces
  `visibility.progress_visible`: it moves to `progress.py` because `ws.py`
  cannot import `visibility.py` (it would be an import cycle). `GET /api/live-agents` keeps keys in
  `store.reports(keys)`. The
  console WebSocket closes 4404 "no live agent for key", before any upstream
  call, when `store.get(key)` is None.
- **D4. Copilot.** With the flag on the board is the request's scoped store.
- **D5. MCP.** The five unscoped work item tools read `_scoped_items(ctx)`,
  which is the unchanged store when the flag is off.
- **D6. Claiming.** With the flag on, `POST /api/events` answers 403 when the
  caller's tenant has no row for the key and the request used a browser key or
  was accepted unsigned (`warn` mode). Updates to own rows are unchanged.
- **Threads.** The row lookups added inside async code (D2, D3 console, D6) run
  in the threadpool, like the calls around them.

## Alternatives rejected

- A tenant field on the progress record or a tenant-keyed hub: the producers
  (poll loop, upstream list) do not know the tenant; the row does.
- A new `store.tenant_of(key)` method: the scoped store already answers it.
- Passing the request tenant to `broadcast`: the event sender is not
  necessarily the row's owner, and the unbound feed and poll loop have none.
- Refusing a request with no `X-Tenant-Id`: changes every route, not this issue.

## Risks

- D6: a multi-tenant deployment with unsigned producers in `warn` mode loses
  their events for new keys (403). Rows then come only from the poll loop or
  `/api/refresh`, owned by `default`. Documented: sign producers first. The flag
  is off in the deployed manifests.
- D6 does not apply with no API keys configured (dev-open): there is no
  authentication to lean on. Documented.
- With the flag on, progress and live agents for a task that has no row yet are
  hidden until an event or a poll creates it (with live progress and upstream
  subscriptions off, that needs an event or `/api/refresh`). Fail closed, and
  documented.
- Rows created by the unscoped poll or `/api/refresh` belong to `default`
  (existing #521 behaviour, `retenant` moves them), so their progress goes to
  `default` only.
- D2 does one row lookup per connected tenant per push.
- Not covered, needs a follow-up issue: `GET /api/audit` and
  `/api/audit/chain` (no tenant column; entries name correlation keys) and the
  fleet-wide counts in the `/api/refresh` reply.
- Not examined: tenant scoping of fleet and telemetry reads.

## Verification

`tests/test_tenant_live.py`: two tenants and one test per path, each run with
the flag on and off (24 tests). A key with no row is in the progress push,
progress list, live agent list and console tests. On current dev 12 fail: every
flag-on test of a leaking path, and both tests of the new `broadcast_item`.
Removing any one guard alone fails at least one test.

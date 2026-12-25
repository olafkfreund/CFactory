---
status: approved
issue: 661
author: olafkfreund
---

# Intent: limit live pushes and live reads to the caller's tenant (CFactory#661)

## Problem

With `CFACTORY_MULTI_TENANT` on, one tenant can see another tenant's work
(checked at dev 38476b9; line numbers are from that commit). The deployed
manifests leave the flag off (issue text, `factory-gitops` `e4de05e8`), so
nothing is exposed today.

Every path that pushes or reads live state:

| Path | Where | Limited today |
|---|---|---|
| `/api/ws` connect snapshot | `routes_ws.py` | yes |
| Snapshot push (poll loop, `/api/refresh`) | `ws.py` `broadcast_snapshot` | yes (#521) |
| Work item push from `POST /api/events` | `routes_events.py:88` | **no**, every client |
| Work item push from the upstream feed with no org binding | `upstream_ws.py:154` | **no**, every client |
| Work item push from an org-bound upstream feed | `upstream_ws.py:154` | yes (#517) |
| Progress push (poll loop) | `progress.py:229` | **no**, every client |
| `GET /api/progress` | `routes_workitems.py:139` | **no** (only under project grants) |
| `GET /api/live-agents` | `routes_live_agents.py:47` | **no** (only under project grants) |
| Console WebSocket `/api/live-agents/{key}/ws` | `routes_live_agents.py:93` | **no** (only under project grants) |
| Copilot board, `POST /api/copilot/ask` | `routes_copilot.py:38` | **no** (only under project grants) |
| MCP list, get, timeline, rollups, anomalies (not card-scoped) | `mcp.py` | **no** |
| MCP card-scoped get, timeline, rollups, anomalies | `mcp.py` `_scoped_items` | yes for the card; the unscoped rollup/anomaly branch is not |
| REST `/api/workitems*`, rollups, anomalies | `visible_store_dep` | yes (#172) |
| Investigation logs and state | `routes_investigations.py` | refused in multi-tenant |
| Server-sent events | none exist | not applicable |
| Audit trail, `GET /api/audit` and `/chain` (names keys) | `routes_actions.py` | **no**; no tenant column. Out of scope |
| `POST /api/refresh` reply (counts only) | `routes_events.py` | **no** (only under project grants). Out of scope |

A second gap matters once reads follow row ownership: `POST /api/events` with a
browser key, or unsigned in `warn` mode, creates a missing row for the caller's
tenant. Any tenant could so claim an unused key and then read its live state.

Root cause: tenant scoping was added per store view (`store_dep`). Paths that
push with no tenant, read a fleet-wide source (progress hub, AIFactory task
list) or call `get_store()` directly never got it.

## Proposed outcome

- **O1.** In multi-tenant mode every push about a work item reaches only the
  clients of the tenant that owns it.
- **O2.** In multi-tenant mode every live read in the table returns only the
  caller's tenant.
- **O3.** A work item with no known owner is pushed and shown to nobody.
- **O4.** Single-tenant behaviour does not change.
- **O5.** In multi-tenant mode only a factory key can give a new key an owner.

## Affected users and systems

Cockpit and MCP users of a multi-tenant deployment. No upstream service, schema
or setting changes.

## Constraints

- No new column, table, setting or dependency.
- Small edits to `upstream_ws.py`, which #673 also changes; no edit to
  `store.py` or `card_intake.py`.

## Open questions

None open. Decided by the manager on the owner's pre-approval of 2026-12-23:

1. Scope is every row marked **no** above and not "Out of scope", not only the
   push and the progress list the issue names. The console and MCP leaks are larger than those.
2. A request with no `X-Tenant-Id` stays the `default` tenant, as documented
   since #172. "Unknown tenant" means a work item with no owning row.
3. A key with no row is shown to nobody on every path: progress push, progress
   list, live agent list and console socket. Each has its own test.
4. A progress push checks the same row and writer as the progress list.
5. An unsigned or browser-key event cannot give a new key an owner
   (multi-tenant only). Single-tenant behaviour does not change at all.

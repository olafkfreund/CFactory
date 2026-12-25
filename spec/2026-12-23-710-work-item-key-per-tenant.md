---
status: approved
issue: 710
intent: intent/2026-12-23-710-work-item-key-per-tenant.md
---

# Spec: a work item is unique per tenant and correlation key (CFactory#710)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Every use of the key alone

| Where | Today | Change |
|---|---|---|
| `work_items` index | unique on the key | unique on `(tenant_id, correlation_key)`; plain index on the key |
| `WorkItemStore._get_row` (get, version, delete, event upsert) | one row at most | scoped: its own row. Unscoped: the oldest |
| `upsert_snapshot`, `record_writers`, `current_task` (poll, refresh) | `_get_row` | multi-tenant: the row showing the task id (`default`'s first), else `default`'s, created if missing. `record_writers` returns `(key, writer)` |
| `WorkItemStore.reports` (restricted views) | dict by key | same row as `_get_row` |
| `WorkItemStore.retenant` | moves the row | reads the source tenant's row; skips a key the target has |
| `ws.broadcast_item` | sends the caller's message to every tenant with the key | sends each tenant its own item; a scoped writer pushes to its tenant only |
| `upstream_ws.handle_message` | catches `IntegrityError` and drops | catch removed; an unbound event is refused by `foreign_to_default` |
| `POST /api/events` without `X-Tenant-Id` (multi-tenant) | `default`; fails on the constraint for another tenant's key | same guard, answers 409 |
| `GET /api/live-agents`, console WebSocket (multi-tenant) | caller has a row for the key | the upstream task is the caller's, by the poll's rule (`listed`) |
| `POST /api/events` with a tenant, `/api/workitems*`, actions, MCP, copilot, search, anomalies | tenant-scoped store | none |
| `LiveProgressHub` (memory, by key), `GET /api/progress` | one record per key | `visible_in` matches the row the writer was recorded on. One record per key stays |
| `reconcile_snapshot`, `prune_dead`, `prune_duplicate_stages` | row by row, by task id | none |
| Cards (`cards.py`, `card_intake.py`, `card_scope.py`) | own tenant column; scoped on the event paths | `card_scope.py`: docstring and `foreign_to_default` |
| Audit entries | filtered by tenant and key (#679) | none |
| Frontend keys, maps, URLs | built from one tenant's list | none |
| `/api/live-agents/{key}/ws` URL, WebSocket message shapes | key | none |

## Migration

Revision `c3a8f1d70e54` after `b4f7a1c92d35`: create the unique
`ix_work_items_tenant_id_correlation_key`, then replace
`ix_work_items_correlation_key` with a plain one. The new index is built first,
so uniqueness never lapses. Every step uses `IF [NOT] EXISTS`.

A database made by `create_all` is stamped at head and runs no revision, so
`WorkItemStore` gets the same swap as an init guard, as `tenant_id` and
`repo_reports` already have.

Existing rows cannot break the new index: it is weaker than the old one.

## An event that names no tenant

Without the old unique index, an unbound event for another tenant's key would
create `default`'s item and could move `default`'s card with the same key (both
tenants have `FCT-1`). `default` takes it only when nobody holds the key,
`default`'s item already shows the task id, a card of `default` sent the task, or
`default`'s item is the oldest and no other tenant's item shows the task id. So a
task that is visibly another tenant's never lands on `default`.

Limit: a primary key that lists every tenant's tasks makes the poll choose one
newest task per key across tenants, and file a task no item shows yet under
`default`. The guide tells operators to bind the primary key to `default`'s org.

Unchanged from today: for a key nobody holds yet, the first unbound event is
`default`'s even if only another tenant has a card for it.

## Rolling update and rollback

- The chart runs one replica with `maxSurge: 0`: the old pod stops first.
- An old replica left running (not a supported setup) keeps working on the new
  indexes. With a shared key it can push another tenant's item, so do not run
  old and new side by side with multi-tenancy on.
- An old image does not start on an upgraded database (`Can't locate revision`).
  Roll back by running `alembic downgrade b4f7a1c92d35` with the new image
  first. It refuses while two tenants share a key.

## Alternatives rejected

- Refusal or warning only: the second tenant still does not work.
- A tenant prefix inside the key: changes API shapes and existing data.
- Oldest row for upstream lists: it wrote `default`'s tasks into another
  tenant's row, and a delete handed the key over.
- The only holder of a key takes its upstream tasks: the same hand-over after a
  delete.
- No `default` row from the poll when only others hold the key: `default` would
  never get poll data for a key another tenant took first.

## Risks

- With the flag on, a tenant sees live progress and the console only for tasks
  its item recorded from its bound socket or `POST /api/events`. Today the sole
  holder of a key sees any agent on it. Two existing tests now record the task.
- A primary key that also lists another tenant's task before that tenant records
  it files the task under `default`, and `default`'s match stays first. This is
  the service-wide key setup the guide warns about.
- Two tenants' rows showing the same task id resolve to `default`. Task ids are
  assumed not to repeat across organisations; this was not checked upstream.
- A tenant with an ingest key is trusted for the task ids it reports, as today.
- With multi-tenancy turned on and then off, a shared key lists twice and an
  action takes the oldest.
- The card poll (`apply_polled`) judges claims across tenants, as today.
- `GET /api/progress` keeps one record per key.
- Postgres was not run. The revision's SQL was generated offline and read.

## Verification

- O1: `tests/test_work_item_tenant_key.py`, `tests/test_upstream_ws_tenant.py`,
  `tests/test_tenant_live.py`.
- O2: `test_single_tenant_behaves_as_before` and the whole suite.
- O3: upgrade, adopted, half-done and downgrade tests on a SQLite file built at
  `b4f7a1c92d35` and filled with rows.

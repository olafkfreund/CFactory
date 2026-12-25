---
status: draft
issue: 710
spec: spec/2026-12-23-710-work-item-key-per-tenant.md
tiers:
  1: "heavy - migration of the work item key"
  2: "heavy - security: a tenant boundary on pushes and live agents"
  3: "light - guide and two docstrings"
reviewers:
  - agy (plan)   # second provider checks the lookup list and the migration
  - agy (diff)   # independent check of the boundary and the upgrade
files:
  - apps/backend/migrations/versions/c3a8f1d70e54_work_items_key_per_tenant.py
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/ws.py
  - apps/backend/cfactory/upstream_ws.py
  - apps/backend/cfactory/routes_live_agents.py
  - apps/backend/cfactory/card_scope.py
  - apps/backend/cfactory/progress.py
  - apps/backend/cfactory/live_agent_proxy.py
  - apps/backend/cfactory/routes_events.py
  - scripts/retenant_work_items.py
  - docs/guides/multi-tenant.md
  - tests/test_work_item_tenant_key.py
  - tests/test_upstream_ws_tenant.py
  - tests/test_tenant_live.py
  - tests/test_visibility.py
  - tests/test_investigation_store.py
  - tests/test_notes_publication_store.py
  - intent/2026-12-23-710-work-item-key-per-tenant.md
  - spec/2026-12-23-710-work-item-key-per-tenant.md
  - plan/2026-12-23-710-work-item-key-per-tenant.md
dependencies: []
---

# Plan: a work item is unique per tenant and correlation key

CFactory, branch off `dev`. The PR says `Closes #710`.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Approved design

- Unique index on `(tenant_id, correlation_key)`; plain index on the key.
  Revision `c3a8f1d70e54` after `b4f7a1c92d35`, plus an init guard for
  databases stamped without running it. Only indexes change.
- A scoped store reads its own row. An unscoped read takes the oldest row
  (`ORDER BY id`), also for `reports`.
- Upstream lists (multi-tenant): a task belongs to the row already showing its
  task id (`default`'s first), else to `default`'s row, which the poll creates
  if missing. Live agents and the console use the same rule (`listed`).
- An event naming no tenant (unbound socket, REST without `X-Tenant-Id`) becomes
  `default`'s only when nobody holds the key, `default`'s row is oldest or shows
  the task, or a `default` card sent it. Otherwise dropped, or 409 on REST.
- A push carries the receiving tenant's own item. A scoped writer pushes to its
  tenant only.
- `retenant` skips a key the target tenant already has.
- The `IntegrityError` catch in `handle_message` goes.
- Downgrade refuses while a key is shared and deletes nothing.
- No change to `card_intake.py`, `cards.py`, `models.py`,
  `status_taxonomy.py`: no model rerun for them. No frontend or response shape
  change; the 409 is new and only with multi-tenancy on.

A tried diff passes these tests (ask the manager for `cf710.patch`).

## Steps

1. Key and migration.
   - New revision file: `upgrade` creates the unique index
     `ix_work_items_tenant_id_correlation_key`, drops and recreates
     `ix_work_items_correlation_key` as plain, all with `if_[not_]exists`.
     `downgrade` raises `RuntimeError` naming shared keys before any change.
   - `store.py`: `WorkItemRow.__table_args__` and no `unique=True`;
     `_ensure_tenant_key_index` after `_ensure_reports_column`;
     `_get_row` orders by `id`; `_picked`, used by `reports`;
     `tenant` property; `retenant` as above.
   - Head assertions in `tests/test_investigation_store.py` and
     `tests/test_notes_publication_store.py`.
   - New `tests/test_work_item_tenant_key.py`.
   - Check: that file, `tests/test_schema_bootstrap.py`. Trap:
     `test_the_migrations_and_the_models_agree` needs the same index names in
     model and revision. Never point a test at Postgres.
2. Tenant boundary.
   - `store.py`: `_upstream_row`, `_upstream_target` (used by
     `upsert_snapshot`, `record_writers`), `current_task`, `listed`,
     `default_takes`. `record_writers` returns `(key, writer)`.
   - `progress.py`: `_current_task` and the record's `row` follow.
   - `ws.py` `broadcast_item`: with multi-tenant on and no progress record,
     limit to `store.tenant` when set and send `view.get(key)` to each tenant.
     Drop the `partial` import.
   - `routes_live_agents.py`: list filter and console use `listed`;
     `live_agent_proxy.py` takes `owned(spec_id)` and checks it on the task it
     is about to stream.
   - `card_scope.py`: `foreign_to_default`, used by `upstream_ws.handle_message`
     and `routes_events.ingest_event`.
   - `upstream_ws.py`: remove the `try/except IntegrityError`.
   - Tests: `test_upstream_ws_tenant.py` (another tenant's unbound run leaves
     `default` alone; `default`'s own run and first-held key still apply; second
     org binding gets its own item), `test_tenant_live.py` (REST guard; the
     fixture records each tenant's agent task), `test_visibility.py`
     (`record_writers` shape).
   - Check: those files.
3. Docs.
   - `docs/guides/multi-tenant.md`: per-tenant keys, which tenant keeps the
     upstream lists, retenant skip, revision and rollback; remove the
     "globally unique" ceiling.
   - Docstrings in `card_scope.py` and `scripts/retenant_work_items.py`.
   - Check: `grep -rn "globally unique" apps scripts docs/guides` finds only the
     GitHub App name in `git-app-install.md`.

## Tests

`PYTHONPATH=apps/backend pytest tests/`, then `ruff check` and
`ruff format --check`. Postgres SQL only by
`alembic upgrade b4f7a1c92d35:c3a8f1d70e54 --sql`; it is not run.

`test_run_refuses_cfactory_from_outside_the_snapshot` failed in the trial
setup both with and without the change (`-o pythonpath=apps/backend`).

## Rollback

Code only is not enough: an old image does not know the revision and does not
start. Stop the backend, run `alembic downgrade b4f7a1c92d35` with the new
image, then deploy the old one. The downgrade refuses while two tenants share a
key; remove or rename one of those rows first.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Each tenant has and sees its own item | `test_two_tenants_hold_the_same_key`, `test_a_push_carries_the_receiving_tenants_own_item`, `test_a_polled_task_never_lands_on_another_tenants_older_row`, `test_deleting_an_item_does_not_hand_its_tasks_to_another_tenant`, `test_live_agents_and_console_go_to_the_tasks_tenant_only`, `tests/test_upstream_ws_tenant.py`, `tests/test_tenant_live.py` | pre-merge |
| O2 Multi-tenancy off is unchanged | `test_single_tenant_behaves_as_before`, whole suite | pre-merge |
| O3 Existing databases upgrade and roll back | `test_an_old_database_upgrades_and_keeps_its_rows`, `test_a_half_done_upgrade_resumes`, `test_downgrade_restores_the_old_index_and_refuses_shared_keys` | pre-merge |

## Evidence

## Review triage

## Deviations

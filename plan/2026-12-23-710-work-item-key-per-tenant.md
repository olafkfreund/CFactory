---
status: approved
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
     `downgrade` raises `RuntimeError` naming shared keys before any change, and
     makes the old unique index before it drops the new one.
   - `store.py`: `WorkItemRow.__table_args__` and no `unique=True`;
     `_ensure_tenant_key_index` after `_ensure_reports_column` (returns early
     only when the new index exists and the old one is plain);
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
     `live_agent_proxy.py` `resolve_task` takes `owned(spec_id)` and returns the
     first task on the key that is the caller's, so another tenant's task listed
     earlier does not hide it.
   - `card_scope.py`: `foreign_to_default`, used by `upstream_ws.handle_message`
     and `routes_events.ingest_event`. There it runs after the existing 403
     check, so a refused caller learns nothing about who holds a key. It reads
     every tenant's rows, also from a scoped store, and refuses a task id that
     another tenant's item shows and `default`'s does not.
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
| O1 Each tenant has and sees its own item | `test_two_tenants_hold_the_same_key`, `test_a_push_carries_the_receiving_tenants_own_item`, `test_a_polled_task_never_lands_on_another_tenants_older_row`, `test_deleting_an_item_does_not_hand_its_tasks_to_another_tenant`, `test_retenant_skips_a_key_the_tenant_already_has`, `test_live_agents_and_console_go_to_the_tasks_tenant_only`, `tests/test_upstream_ws_tenant.py`, `tests/test_tenant_live.py` | pre-merge |
| O2 Multi-tenancy off is unchanged | `test_single_tenant_behaves_as_before`, whole suite | pre-merge |
| O3 Existing databases upgrade and roll back | `test_an_old_database_upgrades_and_keeps_its_rows`, `test_a_half_done_upgrade_resumes`, `test_downgrade_restores_the_old_index_and_refuses_shared_keys` | pre-merge |

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_work_item_tenant_key.py tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` on origin/dev → 19 failed, 32 passed
- 1: 6eed95e2ce
- 1: `alembic upgrade b4f7a1c92d35:c3a8f1d70e54 --sql` (Postgres, printed only, not run) → create unique index, drop old index, create plain index, version update
- 2 red: `pytest tests/test_work_item_tenant_key.py tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` on origin/dev → 19 failed, 32 passed
- 2: `pytest tests/test_work_item_tenant_key.py tests/test_upstream_ws_tenant.py tests/test_tenant_live.py tests/test_visibility.py tests/test_schema_bootstrap.py` → 111 passed
- 3: docs/guides/multi-tenant.md
- O1: `pytest tests/test_work_item_tenant_key.py tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` → passed, part of the 111
- O2: `pytest tests` in four parts → 2650 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev too)
- O3: `pytest tests/test_work_item_tenant_key.py tests/test_schema_bootstrap.py` → passed, part of the 111 (SQLite only)

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] The console looks only at the first task on a key, so another tenant's earlier task hides the caller's own agent => fixed (plan/2026-12-23-710-work-item-key-per-tenant.md)
- agy-plan r1 F2 The order of the 403 and the new 409 is not stated, which could tell a refused caller who holds a key => fixed (plan/2026-12-23-710-work-item-key-per-tenant.md)
- agy-plan r1 F3 An unbound event for a task another tenant's item shows still lands on default when default's item is oldest => fixed (spec/2026-12-23-710-work-item-key-per-tenant.md)
- agy-plan r1 F4 The index guard's condition and the downgrade order are not stated => fixed (plan/2026-12-23-710-work-item-key-per-tenant.md)
- agy-plan r1 F5 With a primary key that lists every tenant, the poll picks one newest task per key and may record a writer on default's item => rejected: the guide tells operators to bind the primary key to the org of default; the limit is now stated in the spec and the guide
- agy-plan r1 F6 No named test for retenant skipping a taken key, nor for refresh on a shared key => fixed (tests/test_work_item_tenant_key.py)
- agy-diff r1: 3 findings
- agy-diff r1 F1 No test on a shared key fails when a scoped writer's push is no longer limited to its tenant => fixed (tests/test_work_item_tenant_key.py)
- agy-diff r1 F2 The guide says default gets a copy of keys other tenants already have, but those events are dropped => fixed (docs/guides/multi-tenant.md)
- agy-diff r1 F3 The half-done upgrade test covers one state only, and refresh is tested through hydrate, which the route calls, not through POST /api/refresh => fixed (tests/test_work_item_tenant_key.py)

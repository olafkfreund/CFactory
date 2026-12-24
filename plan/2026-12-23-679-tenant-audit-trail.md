---
status: approved
issue: 679
spec: spec/2026-12-23-679-tenant-audit-trail.md
tiers:
  1: "heavy - tenant isolation of the audit trail, plus a column migration on a signed chain"
  2: "light - re-record the card model evidence that cards.py makes stale, with its existing gate"
  3: "light - guide and OpenAPI text, checked by reading and a YAML parse"
reviewers:
  - agy (plan) # default plan review; step 1 is heavy
  - agy (diff) # a provider other than the implementer
files:
  - intent/2026-12-23-679-tenant-audit-trail.md
  - spec/2026-12-23-679-tenant-audit-trail.md
  - plan/2026-12-23-679-tenant-audit-trail.md
  - apps/backend/cfactory/audit.py
  - apps/backend/cfactory/api_deps.py
  - apps/backend/cfactory/routes_actions.py
  - apps/backend/cfactory/routes_events.py
  - apps/backend/cfactory/routes_install.py
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/card_intake.py # one line; #676 and #662 are merged first
  - apps/backend/cfactory/card_ops.py # record_dispatch only; #676 and #662 are merged first
  - apps/backend/cfactory/cards.py # one line; #676 and #662 are merged first
  - apps/backend/migrations/versions/b4f7a1c92d35_audit_entries_tenant_id.py
  - tests/test_audit_tenant.py
  - tests/test_card_stage_actions.py # upstream socket, bound and unbound
  - tests/test_investigation_store.py # pinned alembic head
  - tests/test_notes_publication_store.py # pinned alembic head
  - tests/test_visibility.py # its downgrade step assumed the old head
  - verify/ledger.tsv
  - verify/history.tsv
  - docs/guides/multi-tenant.md
  - openapi.yaml
dependencies: []
---

# Plan: tenant-scoped audit trail (CFactory#679)

With `CFACTORY_MULTI_TENANT` on, `GET /api/audit`, `GET /api/audit/chain` and
the `POST /api/refresh` counts cover every tenant.

This work goes on top of CF#669 (which holds #665 and #673). Line numbers are at
its HEAD 54ae840. CF#669, then CF#676, then CF#662 merge before this one. #676
and #662 also edit `card_intake.py`, `card_ops.py` and `mcp.py`. Rebase after
them and make the one-line edits by hand where a hunk no longer applies.

A tried diff of all steps exists outside the repo (`cf679.patch`, relative to
54ae840, tests in `cf679-tests/`). This plan is complete without it.

## Approved design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- D1. Nullable, indexed `audit_entries.tenant_id` (`String(64)`). NULL belongs
  to the deployment. Existing rows are never rewritten.
- D2. The tenant is in the entry HMAC only when not NULL.
- D3. `AuditStore.scoped(tenant)` is `self` with the flag off; else a view that
  stamps writes and filters lists. `default` also lists NULL rows. The chain
  checks always cover every row and share one report cache. `scoped(None)`
  stamps no owner.
- D4. Every writer scopes by the tenant it already has. A dispatch nobody
  typed is recorded under the tenant of its card, so an unbound upstream socket
  writes no unowned rows. The `orphaned_dispatch` entry (#669) carries the
  card's tenant too.
- D5. The deployment's administrator is the `default` tenant.
- D6. `GET /api/audit/chain` is 403 for other tenants.
- D7. `POST /api/refresh` answers other tenants `{"refreshed": {}}`.
- D8. The git install callback has no login. It never records a tenant taken
  from a request header. Success uses the tenant of the verified state row. A
  failed callback records no tenant and the key `tenant:default`.
- D9. `_canonical` uses `values.get("tenant_id")`.

Not part of this issue: writes that hit another tenant's card with the same
`card_key` (CFactory #684).

## Done when

`A` below is `tests/test_audit_tenant.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 A caller's audit list holds only its own tenant's entries | `A`: `test_the_list_is_the_callers_tenant`, `test_a_credential_read_belongs_to_the_card_stores_tenant`, `test_an_mcp_write_belongs_to_the_callers_tenant`, `test_a_finished_install_belongs_to_the_connections_tenant`, `test_a_refused_callback_writes_nothing`, `test_a_failed_callback_records_no_tenant`, `test_a_nobody_typed_dispatch_belongs_to_its_card`; `tests/test_card_stage_actions.py`: `test_an_upstream_advance_is_audited_for_the_cards_tenant` (bound and unbound) | pre-merge |
| O2 Unowned rows, the chain report and refresh counts reach only the deployment admin | `A`: `test_the_list_is_the_callers_tenant`, `test_only_the_deployment_reads_the_chain_report`, `test_refresh_counts_are_for_the_deployment` | pre-merge |
| O3 The chain stays valid and the tenant is signed | `A`: `test_the_tenant_is_signed`, `test_an_existing_database_gains_the_column_and_keeps_its_chain`, `test_the_chain_report_stays_cached_across_requests`; `tests/test_audit.py` | pre-merge |
| O4 Flag off changes nothing | the `single` cases of `A`, and the existing audit tests | pre-merge |

## Steps

1. Write the tests first.
   - New `tests/test_audit_tenant.py`, 28 cases, mostly run with the flag on
     and off. It holds the `A` tests of the table. The callback cases send a
     forged `X-Tenant-Id` on every failure path: cancelled, no state, forged
     state (nothing is written) and an unexpected error (one row, `tenant_id`
     NULL, key `tenant:default`). The dispatch cases call `record_dispatch`
     with and without `orphaned_upstream_id`.
   - `tests/test_card_stage_actions.py`: add
     `test_an_upstream_advance_is_audited_for_the_cards_tenant` (2 cases,
     unbound and bound socket).
   - red: `HOME=$(mktemp -d) python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_audit_tenant.py tests/test_card_stage_actions.py`
     gives 19 failed, 90 passed on the old code.

   Then the code.
   - `audit.py`: import `copy`, `or_` and `DEFAULT_TENANT` (line 47).
     `_canonical` (120-134): after the fixed fields, append the tenant only when
     `values.get("tenant_id")` is not None. Do not add it to `_CANONICAL_FIELDS`.
     `AuditEntry` (206): the column, and add it to `_hashed_values` (224).
     `AuditStore.__init__` (411): `self._tenant = None`. Replace `self._report`
     (429, 599, 624) with a list `self._reports` so copies share it. After the
     `relay_result` guard (435) add the same guard for `tenant_id`, plus
     `CREATE INDEX IF NOT EXISTS ix_audit_entries_tenant_id`. New
     `scoped(tenant: str | None)` and `_own()` (the where clauses). `record`
     (439) stamps `tenant_id=self._tenant`. Both queries in `list` (491) apply
     `_own()`.
   - New migration `b4f7a1c92d35_audit_entries_tenant_id.py`,
     `down_revision = "e1a6c3f0b636"`. Move the pinned head in
     `tests/test_investigation_store.py` and
     `tests/test_notes_publication_store.py`. In `tests/test_visibility.py`
     `test_migration_up_and_down`, downgrade to `4a9f3e6b21c8`, not `-1`.
     The migration's `downgrade()` drops the index and the column
     (`batch_alter_table`); a test checks that both are gone after it.
   - `api_deps.py:94`: `audit_dep` takes `X-Tenant-Id` and returns
     `get_audit_store().scoped(resolve_tenant(...))`. New
     `deployment_admin_dep`: the resolved tenant is `DEFAULT_TENANT`.
   - `routes_actions.py:325`: `audit_chain` raises 403 when not deployment
     admin, after `require_org_admin()`.
   - `routes_events.py:108`: `refreshed` is `{}` when
     `access.restricted or not deployment_admin`.
   - `routes_install.py`: `_audit` (205) takes `tenant: str | None` instead of
     the card store. It writes `audit.scoped(tenant)` with the key
     `tenant:{tenant or DEFAULT_TENANT}`. The failure path (183) passes `None`.
     The success path (194) passes `completed.tenant`.
   - `cards.py` `_audit_credential` (2792): `.scoped(self.tenant)` before
     `.record(`.
   - `mcp.py` `_tool_context` (2108): bind the card store to a local `store`,
     then use `get_audit_store().scoped(store.tenant)`.
   - `card_intake.py:1497`: `on_dispatch(card.card_key, {**result,
     "tenant_id": card.tenant_id})`. The event, socket and poll paths all pass
     here.
   - `card_ops.py` `record_dispatch` (192): when `result` has `tenant_id`, write
     through `ctx.audit.scoped(result["tenant_id"])`. This one writer covers
     `dispatch_card` and `orphaned_dispatch`. `upstream_ws.py` and
     `progress.py` are not edited.
   → verify by `HOME=$(mktemp -d) python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_audit_tenant.py tests/test_card_stage_actions.py tests/test_git_install.py tests/test_audit.py tests/test_actions.py tests/test_orphaned_dispatch.py tests/test_card_poll_settle.py tests/test_card_comments.py tests/test_mcp.py tests/test_visibility.py tests/test_investigation_store.py tests/test_notes_publication_store.py`
   Deps: none
   Traps: run pytest with a temporary HOME. `mypy --strict` must gain no error
   in the changed modules.
   Skills: none
2. After the code commit run
   `factory verify run model-cfactory-card-lifecycle` and commit
   `verify/ledger.tsv` and `verify/history.tsv`: the ledger covers `cards.py`
   and `card_intake.py`.
   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: three gate tests there fail until this is done.
   `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on plain dev.
   Rebase onto #669, #676 and #662 first, as they record the same evidence.
   Skills: none
3. `docs/guides/multi-tenant.md`: new section "Audit trail and refresh" after
   `X-Tenant-Id` resolution (who sees what, `default` is the deployment admin, a
   failed install callback names no tenant, give every user a tenant claim, the
   column, the rollback note below). Remove the "audit trail is not limited"
   ceiling (77). `openapi.yaml`: say the same on `/api/refresh`, `/api/audit`
   and `/api/audit/chain`, with its 403.
   → verify by `uvx --from openapi-spec-validator==0.9.0 openapi-spec-validator openapi.yaml`
   (the blocking CI step in `planning-card-conformance.yml`)
   Deps: 1
   Traps: no CHANGELOG in this repo.
   Skills: none

## Tests

The step 1 and step 2 commands. Expect only the failure plain dev also has.

## Rollback

Do not revert the whole commit, and do not redeploy an older image as it is: the
database is stamped `b4f7a1c92d35`, the startup migration cannot find that
revision, and the backend does not start. With one replica that is an outage.

To undo the behaviour, ship a new image that reverts it but keeps:

- the migration `b4f7a1c92d35` and the `AuditEntry.tenant_id` column;
- the moved head in the two store tests;
- the downgrade target `4a9f3e6b21c8` in `tests/test_visibility.py`;
- `tenant_id` in `_canonical` and `_hashed_values`, or every tenant-stamped row
  reads as `mutated`.

That image shows every tenant the whole trail again, so prefer a fix forward.
Never run the downgrade on a database that holds tenant-stamped rows: it drops
signed values, and those rows then read as `mutated` for good.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_audit_tenant.py tests/test_card_stage_actions.py` on dev without this change → 20 failed, 90 passed
- 1: `pytest tests/test_audit_tenant.py tests/test_audit.py tests/test_visibility.py tests/test_card_stage_actions.py tests/test_investigation_store.py tests/test_notes_publication_store.py` → 200 passed
- 1: `scripts/ratchet_lint.py` with ruff and with mypy → PASSED
- 1: `pytest tests` (the whole suite, with every file step 1 names) → 2409 passed, 1 skipped, 1 failed: test_run_refuses_cfactory_from_outside_the_snapshot, which fails on plain dev on this machine too
- 2: `pytest tests/test_card_lifecycle_model.py` → all passed except that one
- 2: `factory verify run model-cfactory-card-lifecycle` → holds
- 3: docs/guides/multi-tenant.md
- 3: openapi.yaml
- 3: a YAML parse of openapi.yaml → OK, 40 paths; the validator ran on the same file in the trial
- O1: `pytest tests/test_audit_tenant.py` → all passed
- O2: `pytest tests/test_audit_tenant.py` → all passed
- O3: `pytest tests/test_audit_tenant.py tests/test_audit.py` → all passed
- O4: `pytest tests/test_audit_tenant.py -k single` → all passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 The install callback without a session records a failure under the tenant of a request header => fixed (51d6683216)
- agy-plan r1 F2 _canonical must read the tenant with values.get => fixed (51d6683216)
- agy-plan r1 F3 The Done when table leaves out tests the spec names => fixed (51d6683216)
- agy-plan r1 F4 The rollback section leaves out the downgrade target in test_visibility.py => fixed (51d6683216)
- agy-plan r2: 2 findings
- agy-plan r2 F1 The downgrade is not specified and no test sees a downgrade that does nothing => fixed (51d6683216)
- agy-plan r2 F2 dependencies is empty although the work builds on #669 => rejected: the field lists files that change a package dependency, not issues
- agy-diff r1: 3 findings
- agy-diff r1 F1 The evidence leaves out test files and checks that the steps name => fixed (plan/2026-12-23-679-tenant-audit-trail.md)
- agy-diff r1 F2 Only one kind of forged tenant is tested, and a failing test leaves the setting on => fixed (1adb4b1b2b)
- agy-diff r1 F3 The tenant lookup of an MCP call without a store is not tested => fixed (1adb4b1b2b)

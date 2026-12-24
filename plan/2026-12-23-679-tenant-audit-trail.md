---
status: draft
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
  - apps/backend/cfactory/card_intake.py # one line; #673 also edits this file
  - apps/backend/cfactory/card_ops.py # record_dispatch only; #673 also edits this file
  - apps/backend/cfactory/cards.py # one line; #673 also edits this file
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
the `POST /api/refresh` counts cover every tenant. Line numbers are at dev
3427d0a. A tried diff of all steps exists outside the repo
(`cf679.patch`, new test in `cf679-tests/`); this plan is complete without it.

## Approved design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- D1. Nullable, indexed `audit_entries.tenant_id` (`String(64)`). NULL belongs
  to the deployment. Existing rows are never rewritten.
- D2. The tenant is in the entry HMAC only when not NULL.
- D3. `AuditStore.scoped(tenant)` is `self` with the flag off; else a view that
  stamps writes and filters lists. `default` also lists NULL rows. The chain
  checks always cover every row and share one report cache.
- D4. Every writer scopes by the tenant it already has. A dispatch nobody
  typed is recorded under the tenant of its card, so an unbound upstream socket
  writes no unowned rows.
- D5. The deployment's administrator is the `default` tenant.
- D6. `GET /api/audit/chain` is 403 for other tenants.
- D7. `POST /api/refresh` answers other tenants `{"refreshed": {}}`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A caller's audit list holds only its own tenant's entries | `tests/test_audit_tenant.py -k "list or credential"` | pre-merge |
| O2 Unowned rows, the chain report and refresh counts reach only the deployment admin | `tests/test_audit_tenant.py -k "list or chain or refresh"` | pre-merge |
| O3 The chain stays valid and the tenant is signed | `tests/test_audit_tenant.py -k "signed or existing"` | pre-merge |
| O4 Flag off changes nothing | `tests/test_audit_tenant.py -k single` and the existing audit tests | pre-merge |

## Steps

1. Add `tests/test_audit_tenant.py`, see it fail, then:
   - `audit.py`: import `copy`, `or_` and `DEFAULT_TENANT` (line 47).
     `_canonical` (120-134): append `str(values["tenant_id"])` after the fixed
     fields only when it is not None; do not add it to `_CANONICAL_FIELDS`.
     `AuditEntry` (206-233): the column, and include it in `_hashed_values`.
     `AuditStore.__init__` (429): `self._tenant = None`, and replace
     `self._report` with a list `self._reports` so copies share it (599, 624);
     after the `relay_result` guard add the same guard for `tenant_id` plus
     `CREATE INDEX IF NOT EXISTS ix_audit_entries_tenant_id`. New `scoped()`
     and `_own()` (the where clauses). `record` (439) stamps
     `tenant_id=self._tenant`; both queries in `list` (491) apply `_own()`.
   - New migration `b4f7a1c92d35_audit_entries_tenant_id.py`,
     `down_revision = "e1a6c3f0b636"`; move the pinned head in the two tests.
     In `tests/test_visibility.py` `test_migration_up_and_down`, downgrade to
     `4a9f3e6b21c8` instead of `-1`.
   - `api_deps.py:94`: `audit_dep` takes `X-Tenant-Id` and returns
     `get_audit_store().scoped(resolve_tenant(...))`. New
     `deployment_admin_dep`: resolved tenant == `DEFAULT_TENANT`.
   - `routes_actions.py:325-346`: `audit_chain` raises 403 when not deployment
     admin, after `require_org_admin()`.
   - `routes_events.py:108-151`: `refreshed` is `{}` when
     `access.restricted or not deployment_admin`.
   - `routes_install.py:205`: `audit.scoped(store.tenant).record(...)`.
   - `cards.py:2783`: `.scoped(self.tenant)` before `.record(`.
   - `mcp.py:2135`: in `_tool_context` bind the card store to a local `store`
     first, then `get_audit_store().scoped(store.tenant)`.
   - `card_intake.py` `_advance`: `on_dispatch(card.card_key, {**result,
     "tenant_id": card.tenant_id})`.
   - `card_ops.py` `record_dispatch`: when `result` has `tenant_id`, record
     through `ctx.audit.scoped(result["tenant_id"])`. `upstream_ws.py` is not
     edited. #673's poller advances through `_advance`, so it is covered too.
   → verify by `cd <worktree> && python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_audit_tenant.py tests`
   Deps: none
   Traps: run pytest with a temporary HOME.
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails on plain dev.
   Three card model gate tests in `tests/test_card_lifecycle_model.py` report
   the evidence as stale until step 2.
   #673 edits `cards.py`, `card_ops.py` and `card_intake.py`; rebase after it
   merges. It changes the lines around `on_dispatch(card.card_key, result)`, so
   make that one-line change by hand.
   Skills: none
2. After the code commit run
   `factory verify run model-cfactory-card-lifecycle` and commit
   `verify/ledger.tsv` and `verify/history.tsv`: the ledger covers `cards.py`.
   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: three gate tests there fail until this is done. #673 records the same
   evidence, so rebase onto it first.
   Skills: none
3. `docs/guides/multi-tenant.md`: new section "Audit trail and refresh" after
   `X-Tenant-Id` resolution (who sees what, `default` is the deployment admin,
   give every user a tenant claim, the column, the rollback note below); remove the
   "audit trail is not limited" ceiling (77). `openapi.yaml`: say the same on
   `/api/refresh`, `/api/audit` and `/api/audit/chain`, with its 403.
   → verify by `uvx --from openapi-spec-validator==0.9.0 openapi-spec-validator
   openapi.yaml` (the blocking CI step in `planning-card-conformance.yml`)
   Deps: 1
   Traps: no CHANGELOG in this repo.
   Skills: none

## Tests

`python -m pytest -o "pythonpath=apps/backend tests" -q tests`, expecting only
the failures plain dev also has.

## Rollback

Do not revert the whole commit, and do not redeploy an older image as it is:
the database is stamped `b4f7a1c92d35`, the startup migration cannot find that
revision, and the backend does not start. With one replica that is an outage.

To undo the behaviour, ship a new image that reverts it but keeps:

- the migration `b4f7a1c92d35` and the `AuditEntry.tenant_id` column (with the
  moved head in the two store tests);
- `tenant_id` in `_canonical` and `_hashed_values`, or every tenant-stamped row
  reads as `mutated`.

That image shows every tenant the whole trail again, so prefer a fix forward.
Never run the downgrade on a database that holds tenant-stamped rows: it drops
signed values, and those rows then read as `mutated` for good.

## Deviations

None yet.

## Evidence

## Review triage

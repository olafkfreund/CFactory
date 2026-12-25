---
status: approved
issue: 679
intent: intent/2026-12-23-679-tenant-audit-trail.md
---

# Spec: tenant-scoped audit trail (CFactory#679)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- **D1. Column.** `audit_entries.tenant_id`, `String(64)`, nullable, indexed.
  NULL belongs to the deployment. Alembic revision `b4f7a1c92d35` (after
  `e1a6c3f0b636`), and the same startup guard `AuditStore` uses for
  `relay_result`.
- **D2. Signature.** `tenant_id` enters the entry HMAC only when it is not
  NULL. Old rows keep their hash; retagging, adding or removing a tenant is
  reported as `mutated`. `_canonical` reads it with `values.get("tenant_id")`,
  so callers that pass only the fixed fields keep working.
- **D3. Scoped view.** `AuditStore.scoped(tenant)` returns `self` when
  multi-tenant is off, else a copy that stamps `record` and filters `list`.
  `default` also lists NULL rows. `check`, `report` and `verify` always cover
  the whole chain, and the views share the 30 s report cache.
- **D4. Writers.** `audit_dep` resolves `X-Tenant-Id` as `store_dep` does.
  MCP and credential reads scope by the tenant they already hold. A dispatch
  nobody typed (event, upstream socket, poll) is
  recorded under its card's tenant: `_advance` names it in the result it hands
  to the audit sink. The `orphaned_dispatch` entry of #669 goes through the same
  writer, so it carries the card's tenant too.
- **D8. Git install callback.** It has no login, so it never records a tenant
  taken from a request header. A finished install is recorded under the tenant
  of the verified state row. A failed callback records no tenant (deployment
  only) and the key `tenant:default`.
- **D5. Deployment admin.** The resolved tenant is `default` (always true with
  the flag off). Under project grants `require_org_admin` still applies first.
- **D6. Chain report.** 403 for any other tenant.
- **D7. Refresh.** Any other tenant gets `{"refreshed": {}}`, the shape a
  restricted caller already gets (#636). The poll itself still runs.

## Alternatives rejected

- Derive the tenant from the work item of the correlation key at read time:
  no migration, but entries keyed `tenant:<x>` or by a deleted item have no
  row, and the issue asks that the entry records its tenant.
- Give a tenant admin the chain verdict only: the report would show zero rows
  and empty findings, which reads as a clean, empty trail.
- A second signature column, so that older code still verifies new rows: two
  columns, and a writer to the database could strip both unnoticed.
- Per-tenant refresh counts: counts come back from the adapters per service,
  not per tenant. Not asked for.
- A new operator key or setting: not needed to close the leak.

## Risks

- Rollback: an older image does not start on the migrated database (unknown
  revision `b4f7a1c92d35`). Code without `tenant_id` in the signature reports
  tenant-stamped rows as `mutated`, and the downgrade drops the signed values.
  The plan's Rollback keeps the migration, column and signature.
- Not part of this issue: writes that hit another tenant's card with the same
  `card_key` (CFactory #684). `card_key` is unique per tenant only.
- A user without a tenant claim resolves to `default` and so reads deployment
  rows. This is how `default` already works for work items; the guide says to
  give every tenant user the claim.
- A tenant admin's Audit view shows "check unavailable ... HTTP 403" for the
  chain line.
- After the flag is turned on, earlier rows are visible to `default` only.

## Verification

- O1: `tests/test_audit_tenant.py` (list, credential read, MCP, finished git
  install, refused callback, failed callback with a forged `X-Tenant-Id`,
  nobody-typed and orphaned dispatch); `tests/test_card_stage_actions.py`
  (upstream socket, bound and unbound).
- O2: `tests/test_audit_tenant.py` (list NULL rows, chain 403, refresh).
- O3: `tests/test_audit_tenant.py` (signed tenant, existing database gains the
  column, cached chain report); `tests/test_audit.py` (hash of the fixed fields
  only).
- O4: the `single` cases of `tests/test_audit_tenant.py`, and the existing audit
  tests.

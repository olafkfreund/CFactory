---
status: approved
issue: 679
author: olafkfreund
---

# Intent: limit the audit trail and refresh counts to the caller's tenant (CFactory#679)

## Problem

With `CFACTORY_MULTI_TENANT` on, one tenant can read another tenant's data
(checked and reproduced at dev 3427d0a):

- `GET /api/audit` lists every entry. Entries name work items and actors.
  `audit_entries` has no tenant column.
- `GET /api/audit/chain` reports counts and ids of the whole chain.
- `POST /api/refresh` answers with counts over all tenants.

A single-tenant installation is not affected.

## Proposed outcome

- **O1.** In multi-tenant mode a caller's audit list holds only entries of its own tenant.
- **O2.** Entries no tenant owns, the chain report and the refresh counts reach only the deployment's administrator.
- **O3.** The hash chain stays valid, for old and new entries, and an entry's tenant cannot be changed unnoticed.
- **O4.** With multi-tenant off, nothing changes.

## Affected users and systems

Tenant admins of a multi-tenant CFactory, its operator, and the Audit view.

## Constraints

- Reuse the tenant resolution of #172, #661 and #665. No new setting.
- Existing rows are never rewritten.
- Keep the overlap with #673 small.
- Not part of this issue: writes that hit another tenant's card with the same
  `card_key`. That is CFactory #684.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- A caller sees only its own tenant's audit rows and counts. Rows that belong
  to the whole deployment are for administrators of the deployment. Nothing
  changes when `multi_tenant` is off.
- Older rows carry no tenant and are not shown to a tenant's admin.
- The deployment's administrator is a caller in the `default` tenant. CFactory
  has no other operator identity, and a new one needs a new setting.

---
status: approved
issue: 709
author: olafkfreund
---

# Intent: an event socket without an org is the default tenant's (CFactory#709)

## Problem

With multi-tenancy on, `handle_message` in `upstream_ws.py` scopes the stores
only when the socket has an org binding. Without one it uses the unscoped
stores. Confirmed at dev e9e3776 with two tenants on one correlation key: an
event from such a socket settles tenant b's card and writes tenant b's work
item. #704 closed this for the lookup by plan session only.

The existing tests did not show it: the socket tests of #684 run
`handle_message` with multi-tenancy read as off.

## Proposed outcome

- **O1.** With multi-tenancy on, an event from a socket without an org binding writes, advances and pushes only the `default` tenant's cards and work items.
- **O2.** A socket with an org binding still reaches its own tenant.
- **O3.** An event whose key another tenant owns is dropped with a log line, and the socket stays up.
- **O4.** With multi-tenancy off, nothing changes.
- **O5.** The multi-tenant guide says what a tenant without an org binding no longer gets.

## Affected users and systems

Multi-tenant deployments with more than one tenant. A tenant without an org
binding stops getting socket updates. A binding helps only if the primary key
does not hear that tenant: with a service-wide primary key, the primary socket
can claim a tenant's new key for `default` first. Work items already stored under
`default` for other tenants must be moved (`scripts/retenant_work_items.py`).
Single-tenant installations are not affected.

## Constraints

No new setting, table, column or dependency. `routes_events.py` stays as it is.
The rules of #517, #661, #696, #700, #702, #704 and #706 stay.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- The unbound socket is the `default` tenant's, as the issue asks. No fan-out
  to other tenants and no setting to keep the old reach.
- An event for another tenant's key is dropped whole, cards included.

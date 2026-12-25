---
status: approved
issue: 710
author: olafkfreund
---

# Intent: a work item is unique per tenant and correlation key (CFactory#710)

## Problem

`work_items.correlation_key` has a unique index across all tenants. The first
tenant to use a key owns it. Events for a second tenant are dropped
(`upstream_ws.py`), and `POST /api/events` for it fails on the constraint.

This is not rare with multi-tenancy on. Card keys are numbered per tenant and a
dispatch sends `card.card_key` as the correlation key
(`card_intake.py`, `dispatch_card`), so two tenants' first cards are both
`FCT-1`.

Confirmed on current `dev` by a test: the second insert raises
`UNIQUE constraint failed: work_items.correlation_key`.

### Is it worth a migration now?

Against: multi-tenancy is off by default and off in the owner's deployment, so
nobody is hurt today. For: with the flag on, the second tenant does not work on
its first card, and the migration only changes indexes (no row is rewritten, no
table rebuilt). Recommendation: do it now, while the table is small.
The smaller alternative, if rejected: keep the schema and make the guide and a
startup warning say that correlation keys are shared when the flag is on.

## Proposed outcome

- **O1.** Two tenants can each have a work item for the same key, and each reads,
  is pushed and settles cards from its own only.
- **O2.** With multi-tenancy off, behaviour, API shapes and rows are unchanged.
- **O3.** An existing database upgrades on start, keeps every row, can be
  started again safely and can be rolled back.

## Affected users and systems

CFactory backend and its database (SQLite and Postgres). No frontend change: a
tenant's list still has one item per key.

## Constraints

No new dependency, setting, table or service. Use the existing Alembic revisions
and init-time guards.

## Open questions

None. Settled by the manager on the owner's pre-approval of 2026-12-23:

1. An event that names no tenant keeps today's reach: it becomes `default`'s
   only when `default` had the key first or the run is `default`'s own.
2. An upstream task (poll, refresh, live agents, console) belongs to the item
   that already shows its task id, else to `default`'s. Never to another
   tenant's item by age. With the flag on, a tenant therefore sees an agent only
   for a task its item has recorded. This is stricter than today.
3. Downgrade refuses while a key is shared. It never deletes rows.

---
status: approved
issue: 709
intent: intent/2026-12-23-709-unbound-socket-default-tenant.md
---

# Spec: an event socket without an org is the default tenant's (CFactory#709)

## Design

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.
All in `apps/backend/cfactory/upstream_ws.py`, `handle_message`.

1. Where the stores are chosen:
   `tenant = (tenant or DEFAULT_TENANT) if get_settings().multi_tenant else None`.
   The existing `if tenant:` then scopes both stores.
2. Work item keys are unique across tenants. A scoped upsert of another tenant's
   key raises `IntegrityError`. Unhandled, it leaves `handle_message`, closes
   the socket, and the messages behind it are lost during the reconnect. Catch
   it when `tenant` is set, log a warning and return the event, so it is not
   counted as unparseable. This also covers bound sockets, which raise today.

Later uses in the same function, checked:

| Use | With the scoped stores |
| --- | --- |
| `apply_latest` | reads the item in `default` |
| `apply_status` | sees `default` cards only; claimants, plan holders (#704) and dispatch are inside that tenant |
| dispatch recorder | `record_dispatch` scopes the audit store by the card's tenant (#679); unchanged |
| `broadcast_item` | scopes the store per connected tenant itself; the row is `default`'s, so only `default` gets it (#661) |

`routes_events.py` already scopes by `X-Tenant-Id` and is not touched.

`card_intake._plan_holders` (#704) scopes an unscoped store to `default`. No
production caller now passes one with multi-tenancy on. It is kept: a direct
call of `apply_status` can still reach it. `card_intake.py` is not edited, so
the recorded card model stays valid; its comment there still names the relay
socket.

## What a deployment with several tenants loses

The socket opened with a factory's primary key, or with a bare
`..._ORG_TOKENS` entry, no longer reaches other tenants. For a tenant other
than `default` without a binding:

- its work items get no status, timeline entry or live push from the socket;
- its cards are not settled or advanced from the socket.

An org binding gives such a tenant its own socket:
`CFACTORY_<SERVICE>_ORG_TOKENS=tenant=key` opens one more socket per key, scoped
to that tenant (`config.extra_org_bindings_for`). A key equal to the primary is
ignored.

**The binding works only if the primary key does not hear that tenant.**
AIFactory sends every org's events to a service-wide key, and to a user's
unbound key those of all the user's orgs (`event_bus._may_receive`). The primary
must therefore be a key bound upstream to the `default` tenant's org. Otherwise
the two sockets race on a new key. If the primary wins, the work item is
`default`'s, b's socket drops every later event for it, and no socket settles
b's card. Today the same order does settle b's card, through the unscoped card
store (the work item lands in `default` either way). So with a service-wide
primary this change is a loss for b's cards, not only a move to its own socket.
PFactory and TFactory socket filtering and the live key setup were not checked.

**Existing rows.** Work items the unbound socket or an unscoped path created for
other tenants are `default`'s. Their cards are no longer settled by the primary
socket, and a new binding drops their events, until the rows are moved with
`scripts/retenant_work_items.py --tenant <t> --keys-file keys.txt`.

Without a binding the tenant still has `POST /api/events` with `X-Tenant-Id`,
`POST /api/refresh`, and the progress poll for card stages
(`CFACTORY_LIVE_PROGRESS`).

One case in `default` also changes: a `default` card joined to a key whose work
item another tenant owns is no longer settled by the socket. `POST /api/events`
for `default` already fails on such a key. The progress poll still settles it.

## Alternatives rejected

- Scope only the cards: the work item of another tenant is still written.
- Scope in `start_subscribers`: passes `tenant="default"` with multi-tenancy off
  too, and leaves other callers of `handle_message` open.
- Let the unbound socket skip a key claimed only by other tenants' cards. It
  would narrow the race for card keys without a migration, but not for keys with
  no card. Not in this change; the owner may ask for it.
- Write the `default` card when the work item is another tenant's: needs a work
  item built outside the store. The documented limit is the unique key; the fix
  for it is a `(tenant_id, correlation_key)` constraint, a migration.

## Risks

- A multi-tenant deployment that relied on one socket for all tenants sees the
  other tenants stop updating. The guide and the PR say how to bind them, which
  key the primary must be, and how to move existing rows.
- With a service-wide primary, bindings do not restore the other tenants (above).
  The full fix is a key unique per `(tenant_id, correlation_key)`: a migration,
  left to a follow-up issue.
- The catch would also hide another integrity error of a scoped upsert. The only
  unique constraint on the table is the key, and the store already retries the
  insert race once.

## Verification

- O1: `test_no_org_binding_settles_the_default_card_only`,
  `test_no_org_binding_leaves_another_tenants_card_and_work_item`,
  `test_unbound_upstream_push`.
- O2, O3: `test_an_org_bound_socket_still_reaches_its_tenant`.
- O4: `test_multi_tenant_off_is_unscoped`.
- The limit of a service-wide primary:
  `test_an_unbound_socket_that_reads_a_new_key_first_owns_it`.
- O4 also: `test_multi_tenant_off_still_raises_an_integrity_error`.
- O5: read `docs/guides/multi-tenant.md`.

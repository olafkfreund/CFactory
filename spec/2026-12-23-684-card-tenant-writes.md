---
status: approved
issue: 684
intent: intent/2026-12-23-684-card-tenant-writes.md
---

# Spec: a write for a card stays in that card's tenant (CFactory#684)

## Design

Five small changes. Decided by the manager on the owner's pre-approval of
2026-12-23.

1. `card_intake.apply_status`: after the card is found and its view of the item
   is built, `cards = cards.scoped(card.tenant_id)`. The view is built before,
   because it needs every claimant of the key, in every tenant.
2. A card is named by `(tenant_id, card_key)` wherever claimants are compared:
   `card_intake._card_for_event` and `card_scope.other_claimants`.
3. `card_scope.effective_repository_id` scopes the store to the card's tenant.
   Repository ids are unique across tenants, so claimants in two tenants are
   never "the same repository", and the existing fallback refuses to guess.
4. `issue_import.poll_once` scopes its store to `store.tenant`. The card it finds
   by issue reference may be another tenant's, so scoping to the found card would
   be wrong here: the poll is the `default` tenant's.
5. `card_scope.matches_event` also compares the run's own ids, `upstream_id` and
   `listed_id`, not only `ref`. When the intake answers with the correlation key,
   `ref` is that shared key, and an event that names the run would be tied to no
   card and dropped.

Already right: `apply_polled` (scoped since #673), `_deliver_issue_state`, every
request path (REST and MCP stores are scoped with the flag on), investigation
leases, stop and recover (request paths). There is no start-up recovery of card
stages. No comment or issue write-back follows from an event.

## Alternatives rejected

- A `tenant` argument on `_settle`, `_advance` and the others: easy to forget.
- Refusing every write by `card_key` on an unscoped store inside `CardStore`:
  much wider, and every single-tenant path uses an unscoped store.
- Counting the poll's claims by project as well: two tenants with the same
  TFactory id in different projects get no polled result today. That is a missing
  result, not a write to the wrong card, and their events still settle them.
- Giving the unbound socket the work item's tenant: a new key defaults to
  `default`, so it is not proof of who sent the run.

## Risks

- A card of a non-default tenant with no dispatch match is no longer picked when
  another tenant shares the key. That is the point; the existing warning is logged.
- Unbound events of a non-default tenant now use that tenant's repository and
  credential for the next stage, as the request path already does.
- The background poll no longer syncs an issue that only another tenant's card
  tracks. If a `default` repository holds that issue, it can appear as a new card
  in `default`. Operators of a multi-tenant deploy will see this as new.

## Verification

- O1: tests in `tests/test_card_tenant_writes.py` through the unbound socket and
  the poll settle.
- O2: an event both tenants sent changes neither card.
- O3: a poll pass with a globex card on the same issue reference.
- O4: the existing card, poll and import tests.

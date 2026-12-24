---
status: approved
issue: 684
author: olafkfreund
---

# Intent: a write for a card stays in that card's tenant (CFactory#684)

## Problem

Card keys are numbered per tenant, so two tenants can both have `FCT-1`. The
upstream socket with no org binding and the issue poll hold a card store with no
tenant. They find a card and then act on `card_key` alone. Confirmed at dev
72cbab5 plus CF#679 (8a69f44):

- A completed event for globex's card is lost, and a status write lands on
  acme's card.
- Claimants of a correlation key are told apart by `card_key`. So acme's `FCT-1`
  is not seen as a rival of globex's `FCT-1`. An event both tenants claim is
  given to the oldest card, and one tenant's events can settle the other's stage.
- The card's repository is looked up in the `default` tenant, whoever owns it.
- The issue poll (`default` tenant) updates another tenant's card when that card
  has the same issue reference or card key.

## Proposed outcome

- **O1.** With two tenants' `FCT-1` on one key, an event or a poll writes only the card of the tenant that sent the run, and sends its next stage as that tenant.
- **O2.** An event with no tenant that cannot be tied to one tenant's card changes no card.
- **O3.** The issue poll reads and writes only the `default` tenant's cards.
- **O4.** With multi-tenant off, nothing changes.

## Affected users and systems

Tenants of a multi-tenant CFactory. A single-tenant installation is not affected.

## Constraints

No new setting, table, column or dependency. No tenant argument threaded through
the card functions.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23: scope the
store once, where the card has been found.

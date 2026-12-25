---
status: approved
issue: 694
author: olafkfreund
---

# Intent: a result is not dropped when two projects share a TFactory task id (CFactory#694)

## Problem

When a completion event is lost, the progress poll finishes the stage from the
upstream's task list. TFactory task ids repeat across its projects. The poll
groups rows by service and task id and skips the card when the id has more than
one row. The project check comes after that, so it never chooses. The card
never gets its result.

Reproduced at a89fbbd. Two other things in the same path cause the same drop:

- the TFactory adapter blanks `project_id` when one work item's task id is in
  two projects, so the poll cannot tell the rows apart;
- the claims counter counts ids without the project, so two cards with the same
  id in different projects block each other.

## Proposed outcome

- **O1.** A card takes the listed result of the TFactory project it was sent to,
  also when another project lists the same id.
- **O2.** Two cards with one id in two projects each take their own result.
- **O3.** A result never reaches a card of another tenant or project. When it is
  unclear which card owns a result, the poll skips it.
- **O4.** A card that sent nothing to TFactory does not block another card.

## Affected users and systems

CFactory users with `CFACTORY_LIVE_PROGRESS` on, test stages only.

## Constraints

- No new setting, table, service or dependency.
- Work items must still name no project when the listing is ambiguous (#672).

## Open questions

None. Settled in the spec, decided by the manager on the owner's pre-approval of
2026-12-23.

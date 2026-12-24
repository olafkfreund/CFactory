---
status: approved
issue: 673
author: olafkfreund
---

# Intent: a result seen only by polling also finishes the card's stage

## Problem

When a completion event is lost, the poll loop and `POST /api/refresh` update
the work item but never the card. The stage stays `dispatched`, the card stays
`in_progress`, and the next stage of a run is never dispatched.

This holds for all three factories. Neither path calls the code that settles a
stage.

Reproduced on this branch: the listing said the test task was `completed`;
after one poll pass and one refresh the stage was still `dispatched`.

## Proposed outcome

- **O1.** A final result seen by the poll loop, and still listed some minutes
  later, finishes the matching in-flight stage without a completion event, and a
  run goes on to its next stage. `POST /api/refresh` does not do this.
- **O2.** It happens once. A late event, a later poll, two callers at once, or a
  person pressing `run` or `stop` during a send do not send a stage twice or
  lose track of it.
- **O3.** A result left over from an earlier run of the same task does not
  finish a newer attempt.
- **O4.** A card stranded before the deploy is finished, and nothing is
  dispatched after it by polling. Not a TFactory stage with no recorded project
  (dispatched before #672): polling leaves it.
- **O5.** The poll never settles the wrong card, and leaves the card status an
  event would leave.

## Affected users and systems

Every card whose stage was dispatched to PFactory, AIFactory or TFactory.

## Constraints

- One settlement path: the existing settle and advance code in `card_intake`.
- The event path keeps its behaviour, apart from the new dispatch claim.
- Polling acts only on cards with an in-flight stage.
- A read-only key must not be able to finish or dispatch a stage.
- The event gets there first: polling is the backstop for a lost one.
- A stuck or stalled result is left to the event.
- An outage or a partial listing must not finish or fail a stage.
- A TFactory result counts only for the project the stage was sent to.
- No new table or setting.
- #675 also changed stop state in the settle code; its `ended` key stays.

## Open questions

None. Decided by the manager under the owner's delegation of 2026-12-23:

- Polling acts only on cards with an in-flight stage, and settles only on fresh
  final results. A polled `stuck` is left to the event.
- Polling may dispatch the next stage of a run.
- Cards stranded before the deploy are settled without dispatching.
- This is built after #675. #675 and #672 are merged.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- A TFactory result settles a stage only when the dispatch entry's
  `upstream_project` equals the listed row's project. If either is missing, the
  poll does not settle it.
- Every write by the poll checks the attempt again under the row lock.
- The claim before a dispatch uses the send window that a stop uses, and checks
  the whole sequence in the same locked write.
- While a claim is active, a stop and a person's run or stage action for that
  stage are refused. After the window they work as before.
- The polled status equals the one an event would leave, for every combination
  of stage states.
- Ambiguity is counted over every card with a dispatch record, in every tenant,
  soft-deleted cards too. The write always uses the tenant-scoped store.
- The 10 minute wait, no settling through refresh, and only final fresh results
  stay.

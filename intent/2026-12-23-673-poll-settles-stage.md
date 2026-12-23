---
status: draft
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
- **O2.** It happens once. A late event, a later poll or two callers at once do
  not dispatch a stage twice.
- **O3.** A result left over from an earlier run of the same task does not
  finish a newer attempt.
- **O4.** A card stranded before the deploy is finished, and nothing is
  dispatched after it by polling.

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
- No new table or setting.
- Implement after #675, which also changes stop state in the settle code.

## Open questions

None. Decided by the manager under the owner's delegation of 2026-12-23:

- Polling acts only on cards with an in-flight stage, and settles only on fresh
  final results. A polled `stuck` is left to the event.
- Polling may dispatch the next stage of a run.
- Cards stranded before the deploy are settled without dispatching.
- This is built after #675.

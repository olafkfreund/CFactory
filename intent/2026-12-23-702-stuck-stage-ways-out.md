---
status: approved
issue: 702
author: olafkfreund
---

# Intent: ways out for card stages that are still stuck after #700

## Problem

Checked on `dev` at 7e606c1 with fakes and SQLite, not against running services.

- A stop of a run with no stored id sends nothing (`no_upstream_id`) and says
  nothing about what to do. A `test` run like that cannot be marked either.
- A `plan` attempt from before #673 has no `upstream_id` and no `listed_id`,
  but its `ref` holds the session id. CFactory does not read it.
- TFactory refuses Recover (409, or reset without a start) for triaged tasks,
  dead-process tasks and `pending` tasks. The stage shows TFactory's sentence,
  such as "Task is already active", and no next step.
- A PFactory session approved between the status read and the discard is
  discarded.
- PFactory's completion events do not reach a card's `plan` stage. This is so
  for the first plan too, not only the second: the card key is the session id,
  PFactory's event key is `pf-<session_id>` (read in PFactory `dev`). The poll
  settles the stage, so it is late, not stuck.

## Proposed outcome

- **O1.** A `plan` stage sent before #673, whose session id is only in `ref`, can be stopped and planned again.
- **O2.** A `test` run with no task id can be marked ended by a person, 15 minutes after the first stop request, with the existing warning. It never reads as confirmed.
- **O3.** A stop of a run CFactory has no id for, and a test TFactory refuses
  with nothing re-run, answer with what the person has to do.
- **O4.** No new path marks a `code` or `plan` run. No message advises deleting
  a task after a lost answer. No message claims a task exists when CFactory
  does not know it. An older test is never re-run past a newer one.

## Affected users and systems

People using the planning board and `cfactory_stop_card_stage`. CFactory only.

## Constraints

- A mark never hides a live run. No stage runs twice in parallel. No green card
  from a result that is not its own. A re-run says it tested the earlier
  snapshot.
- PFactory and TFactory are not changed.
- No new setting, dependency, table, route or status.

## Open questions

None. Settled, each Decided by the manager on the owner's pre-approval of 2026-12-23:

- A `test` run with no task id may be marked after the 15 minute wait. This
  replaces #696's "a mark needs a stop that was really sent" for this one case.
- A `code` run and a plan with no id at all are refused with instructions.
- After a test ingest answers 409 and nothing is re-run, the stage detail adds
  one conditional sentence, the same in every case. Decided by the manager on the owner's pre-approval of 2026-12-23.
- Points 3 and 4 of #702 moved to their own issues: the discard race to
  PFactory#1271, the plan events to CFactory#704. The PR says `Closes #702`.
  Decided by the manager on the owner's pre-approval of 2026-12-23.

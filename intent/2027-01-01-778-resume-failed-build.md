---
status: approved
issue: 778
author: olafkfreund
---

# Intent: Run on a failed card continues the build

## Problem

Run (or Code) on a card whose build failed sends the card to AIFactory as new
work. AIFactory makes a second task and builds everything again. On 2026-12-31
all 11 steps of the first task were built and only the final checks had failed.
The work was paid for twice, and the new build did not use the approved plan.

## Proposed outcome

- **O1.** When AIFactory still has the failed task, that task is recovered and
  restarted. No second task is made.
- **O2.** When AIFactory no longer has it, the card is sent again with its
  approved plan.
- **O3.** A card with an approved plan is never built from its card text alone.
- **O4.** A double click, or two people pressing Run, starts one build.
- **O5.** When CFactory cannot tell whether the task exists, it sends nothing and
  says why.

## Affected users and systems

Everyone who presses Run, Code or moves a card to Ready in CFactory. AIFactory
is called (existing routes); it is not changed.

## Constraints

- CFactory only. Stay out of the code of #722 and #723.
- No new card column and no new button.

## Open questions

- A build a person **stopped** is also resumed by this design, not built again.
  Is that right, or must a stopped card start fresh?

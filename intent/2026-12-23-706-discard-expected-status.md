---
status: approved
issue: 706
author: olafkfreund
---

# Intent: stop a plan only in the status that was read

## Problem

A plan stop reads the PFactory session and then discards it
(`card_intake._discard_plan`). PFactory discards from any status. A plan approved
between the two calls is discarded, and the record of an accepted plan is
rewritten. The guide says so (`docs/guides/planning-board.md`, "Stopping a
plan"), and the code marks it as a `shortcut:`.

Checked on `dev` (88de5da): the discard body is `{actor, reason}` only. Six
of the new tests of step 1 fail on this code.

PFactory `dev` (44932260, PFactory#1271 as PR #1272) now takes an optional
`expected_status` on discard. CFactory does not send it.

## Outcome

- **O1.** A plan approved or emitted after CFactory read it is not discarded, and
  the person is told it is kept.
- **O2.** A session discarded in between counts as stopped.
- **O3.** A session in any other new status is not stopped, and can be stopped
  again.
- **O4.** Against a PFactory without #1271 nothing is discarded, and the person is
  told to update PFactory.

## Affected

People who stop a plan stage from the board, over REST or over MCP. PFactory must
be deployed first.

## Constraints

- The rules of #696, #700, #702 and #704 stay.
- The discard is never sent without `expected_status`.
- `verify/` is changed only by `factory verify`.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- An older PFactory means a refused stop, not a fallback.

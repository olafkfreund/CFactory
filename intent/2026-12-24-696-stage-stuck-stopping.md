---
status: approved
issue: 696
author: olafkfreund
---

# Intent: a person can end a stage that stays "stopping"

## Problem

A stop that TFactory answers with 404, or does not answer, leaves the stage
`stopping` (`card_intake._relay_stop`). Checked on `dev` (03b458a) with tests:

- The stage cannot be dispatched again (`stage_stopping`). The stop itself can be
  repeated after 15 s, but TFactory gives the same 404 while it does not know the
  run.
- A `stuck` report is ignored.
- A late `done` makes the stage `stopped` and the card `blocked`. Sending the test
  again is then refused by TFactory (409, the workspace exists), so a finished
  test is lost.

TFactory's 404 means "not running here". By its
`plan/2026-12-12-1785-stop-during-ingest.md` that also covers a run that is still
generating, evaluating or triaging (newer `dev` answers 409 while a verify Job
runs, #1870). So a 404 is no proof that the run ended.

## Proposed outcome

- **O1.** A person can mark a `stopping` test stage `stopped`. It needs a stop
  that was really sent and answered 404, or a real attempt that got no answer (no
  connection or gateway error) 15 minutes after the first stop request. A mark
  never reads as a confirmed stop.
- **O2.** A person can take the `done` or `failed` result the factory reported
  for a `stopped` stage, also when it was reported after the mark.
- **O3.** No mark leads to two runs of one stage side by side, and a stop still
  hits exactly the run it names.
- **O4.** The mark works over REST, MCP and the board, with the stop's scope and
  an audit entry of its own.

## Not covered

- A mark does not make TFactory accept a second test. It refuses one while the
  card's first workspace exists (409), unless that was a stopped planner. The way
  to a new result is to re-run the task in TFactory, then take the result.
- A `plan` run, or a run with no task id, is ended only by a report. No stop is
  sent for it, so it can never be marked. It can stay `stopping` for good.
  Follow-up to file.

## Affected users and systems

Planning board users, MCP clients, CFactory's card store and audit trail.
RFactory reads the stop route; it sees no change unless it sends the new field.

## Constraints

- Every rule of #584 stays for automatic writes (reports, dispatches, stops).
- D4 of #584: the human click is on the client's page; CFactory enforces write
  scope and audits.
- No database change, no new route or tool.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- `stuck` stays ignored: it is not an end. O1 is the way out.
- A late `done` still writes `stopped`. A person takes the result (O2).
- A marked stage keeps the status `stopped`. The answer, the notice and the card
  chip say `marked ended, not confirmed`.
- A stop refused with 409 starts the 15 minutes again.
- The mark without a factory report is for TFactory runs only.
- A stop that was not sent is not "no answer". This covers a run with no task id
  and a stop whose send window was over.

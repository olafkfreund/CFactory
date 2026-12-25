---
status: approved
issue: 713
intent: intent/2026-12-25-713-claim-first-stage-send.md
---

# Spec: a stage is sent once

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. `card_intake._claim` runs for every send in the same locked write. The stored
   entry must have the `status`, `run_id` and `revision` the caller read, so a
   caller with an old card is refused.
2. A send of a stage that is not queued first records it as a queued attempt
   with `claimed_at`, through `_merge_run`, so the earlier attempt moves to
   `history`. The entry gets `revision: 0`; the answer's write makes it 1, as
   before.
3. That entry is marked `pressed`. `_advance` does not send a `pressed` entry,
   so only a person can send a lost single press again. A stage the sequence had
   already queued gets no mark: a later event sends it again, as before.
4. The claim lapses after `_STOP_RELAY_GRACE_S` (15 s), longer than the 10 s
   upstream timeout. A retry keeps the same `run_id`. The "claimed too long ago
   to send" check now applies to every send.
5. The pressed stage button reads `Plan…` with `aria-busy`, and the card's stage
   buttons are disabled until the answer arrives.

6. Everything that decides the card status or the next send (an event, a poll,
   a stop, the stop guards on a write, the sequence and issue sync) reads a `queued`
   `pressed` entry as the attempt before it, from `history`, or as nothing. The
   older attempts stay in that reading. A lost press then changes the card
   status and the sequence no more than it did before this change.
7. A stop of a lost press records `stopped; the send got no answer, check the
   factory for a run`.
8. `onStage` returns `Promise<void>`, so a board that drops the promise does not
   type-check.

A caller that read the card before the claim gets `stage_already_running`
while the send is out, and the existing "superseded" answer after it.

## Alternatives rejected

- `claimed_at` on an entry without the `queued` status: every reader of a stage
  would need a second notion of "in flight", and each result write would have to
  clear it.
- A new status or table: not needed.
- An idempotency key sent upstream: needs changes in three other services.
- Guarding only the buttons: MCP, other operators and replicas stay open.

## Risks

- A dead process leaves the stage `queued` until a person presses again or
  stops it. The board has no Stop for a queued stage; that is MCP or REST
  (`cfactory_stop_card_stage`). The stage record never takes the lost run's
  result.
- Editing or re-promoting a `ready` card sends a lost press again, as it did
  before. Only completion events are kept from sending it.
- A lost send of a stage that `run` had queued is sent again by a later
  completion event once the claim lapses, as before. The upstream may then get
  it twice.
- The upstream may have received the lost send. Pressing again then sends a
  second one. CFactory cannot tell; the guide says to look first.
- A `409` recovery on `test` (#700) makes more than one upstream call and can
  outlast 15 s. A queued attempt already has this limit.
- The upstream timeout is per network operation, not total. Same limit.
- A stop of a claimed stage answers
  `stop_in_progress`, as for a queued one.

## Verification

- O1: `tests/test_card_stage_claim.py`, the second-press and old-card tests.
- O2: `test_a_claim_left_by_a_dead_process_lapses`.
- O3: `test_an_event_does_not_send_a_press_that_got_no_answer`.
- O4: `apps/frontend-web/src/cardStageSending.test.tsx` and `tsc --noEmit`.
- O5: `test_a_press_that_got_no_answer_does_not_hold_back_the_verdict` and
  `test_a_press_with_no_answer_leaves_the_earlier_attempt_standing`.
- Design 6: `test_a_lost_press_does_not_hide_a_stop_from_another_stage_s_verdict`,
  `test_a_lost_press_does_not_hide_a_stop_from_the_sequence`,
  `test_a_lost_first_press_does_not_stop_the_issue_from_moving_the_card`,
  `test_a_lost_press_does_not_change_what_a_settled_stage_makes_the_card` and
  `test_a_lost_earlier_press_does_not_hold_back_the_sequence`.

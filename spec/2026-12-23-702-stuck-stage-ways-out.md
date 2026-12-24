---
status: draft
issue: 702
intent: intent/2026-12-23-702-stuck-stage-ways-out.md
---

# Spec: ways out for card stages that are still stuck after #700

## Design

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

In `apps/backend/cfactory/card_intake.py`:

1. **Plan session id.** `_session_id` returns `upstream_id`, else `listed_id`,
   else `ref`. Before #673 `ref` was the only copy, taken from that attempt's
   own ingest answer (`session_id`). `_discard_plan` still reads the session
   first: a value that is not a session gets no 2xx and nothing is discarded;
   an `approved` or `emitted` one is kept.
2. **Mark without a task id.** `_mark_blocker` skips the "was a stop sent and
   not answered" checks when the reason is `no_upstream_id`. The service check
   (TFactory only), the 15 minutes from `stop_requested_at`, the `stopping`
   state, the audit row and the `marked, not confirmed` text stay. A send that
   was skipped because its window was over is still never marked.
3. **What to do, no id.** A stop answered `no_upstream_id` carries a `detail`
   per service (`_NO_ID_HELP`). The board already shows `detail`.
4. **What to do, Recover refused.** When Recover answers 409, or 2xx without a
   restart, the failed stage's detail adds: open task `<project>:<id>` in
   TFactory; if it is not running, read its report, delete the task and press
   Test again. Deleting frees the id, so the next ingest is a new run (read in
   TFactory `dev`, `delete_task`, not run). Any other failure adds nothing: a
   run may exist.
5. **What to do, 409 and nothing to recover.** A stopped or marked test with no
   task id, or no TFactory project, cannot be recovered. When TFactory answers
   409 and there is such an attempt, the detail adds: if TFactory still has task
   `<card key>`, open it; if it is not running, read its report, delete it and
   press Test again. Other 409s add nothing. `_stopped_test` also stops at a
   marked attempt with no id, so an older run is never re-run past a newer one.

### Why a mark without a task id is safe enough

A second test of the same card goes to the same TFactory `spec_id` (the card
key). TFactory answers 409 while the first workspace exists, except for a
stopped planner, which is not running. CFactory cannot Recover without the id.
So no second run starts beside a live one. This is the same ground as #696.
That 409 is no dead end: design 5 says what to do.
A late report is stored as `ended` and a person takes it, as today.

### Lifecycle transitions

- `test`: `stopping` to `stopped` (marked) is now also reachable when no stop
  could be sent, after 15 minutes.
- `plan`: `stopping` or `dispatched` to `stopped` (confirmed discard) is now
  also reachable for attempts from before #673.
- No new status. The model `model-cfactory-card-lifecycle` covers no stops; it
  is rerun for the changed source, not extended.

## Not changed

- A `code` run with no task id stays `stopping` until AIFactory reports it: a
  mark could let a second build run beside it.
- A plan with no id at all (no `session_id` in PFactory's answer): the card
  stays `stopping`; the person makes a new card.
- **Discard race.** PFactory's `POST /{session_id}/discard` would need an
  `expected_status` in `DiscardBody` and answer 409 when the session has
  another one. File on PFactory.
- **Plan events.** Making them arrive needs either a card lookup by the plan
  attempt's session id, or a different card key, which code and test share.
  Neither is small. The poll settles the stage about 10 minutes after PFactory's
  list first shows the result.
- **Points 3 and 4 of #702 stay open.** CFactory shows no message for the discard
  race (it cannot see that it happened); the guide says what to check. The PR
  says `Part of #702`, not `Closes`, until two follow-ups exist: PFactory
  `expected_status` on discard, and a plan event key that reaches the card.

## Alternatives rejected

- Mark `code` or `plan` runs without an id: #696 and #700 refuse both.
- Mark at once when there is no id: the run may be going; the wait stays.
- Stop a `code` or `test` run by its `ref` when `upstream_id` is missing: ids
  repeat across TFactory projects (#694), so it could stop another run.
- Let CFactory delete the TFactory task itself: it removes a report unseen.
- Return `pf-<session_id>` as the card key: it changes the key code and test
  thread on, and PFactory keys an emitted session by repo and issue anyway.

## Risks

- A person marks a live test run without looking. It keeps running; a second
  test is refused while its workspace exists. Same as #696.
- If the intake project setting changed since the run was sent, a re-send after
  a mark goes to another TFactory project and can run beside it. Same as #696.
- A person deletes a running TFactory task against the message. TFactory's own
  delete does not check that.
- The TFactory delete then ingest path was read, not run.

## Verification

- O1: `test_a_plan_sent_before_673_is_discarded_by_its_ref`,
  `test_a_plan_sent_before_the_fix`.
- O2: `test_a_test_run_with_no_id_is_marked_only_after_the_wait`,
  `test_a_run_with_no_task_id_is_marked_after_the_wait`.
- O3: `test_a_run_with_no_id_says_what_to_do`,
  `test_a_refused_recover_says_what_to_do`,
  `test_a_409_after_an_unnamed_run_says_what_to_do`.
- O4: `test_a_code_run_with_no_id_is_never_marked`,
  `test_a_recover_without_an_answer_does_not_advise_deleting`,
  `test_an_older_test_is_not_recovered_past_an_unnamed_marked_one`.

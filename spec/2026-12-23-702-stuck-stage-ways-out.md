---
status: approved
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
4. **What to do, test refused.** The test ingest answered 409 and either no
   Recover was possible, or Recover answered 409, or 200 without a restart. The
   failed stage's detail then ends with one sentence, the same in every case:

   > If TFactory already has a task for this card, open it there; only if it is not
   > running and its report is no longer needed, delete it and press Test again.

   It claims no task exists. So it is right after a repository change, a changed
   card text, a rebuild, and for a card whose test CFactory never sent.
   TFactory's own reason stays beside it: Recover's when Recover was sent, else
   the ingest's. Status 0, 5xx or any other lost answer adds nothing: a run may
   exist. Deleting frees the id, so the next ingest is a new run (read in
   TFactory `dev`, `delete_task`, not run). Decided by the manager on the owner's pre-approval of 2026-12-23.
5. **No older re-run.** `_stopped_test` stops at the newest dispatched attempt
   with no `upstream_id`, marked or not. It never re-runs an older run past it.
   No other history walk is added. Decided by the manager on the owner's pre-approval of 2026-12-23.

### Why a mark without a task id is safe enough

A second test of the same card goes to the same TFactory `spec_id` (the card
key). TFactory answers 409 while the first workspace exists, except for a
stopped planner, which is not running. CFactory cannot Recover without the id.
So no second run starts beside a live one. This is the same ground as #696.
That 409 is no dead end: design 4 says what to do.
A late report is stored as `ended` and a person takes it, as today.

### Lifecycle transitions

- `test`: `stopping` to `stopped` (marked) is now also reachable when no stop
  could be sent, after 15 minutes.
- `plan`: `stopping` or `dispatched` to `stopped` (confirmed discard) is now
  also reachable for attempts from before #673.
- No new status. `model-cfactory-card-lifecycle` has the transitions
  `dispatch`, `reports running`, `succeeds`, `fails`, `is stuck` and `wait`.
  This change alters none of them; stop, mark and Recover are not modelled. The
  model is rerun for the changed source, not extended.

## Not changed

- A `code` run with no task id stays `stopping` until AIFactory reports it: a
  mark could let a second build run beside it.
- A plan with no id at all (no `session_id` in PFactory's answer): the card
  stays `stopping`; the person makes a new card.
- **Discard race** (point 3 of #702). Moved to PFactory#1271: PFactory's
  discard needs an expected status. The guide says what to check.
- **Plan events** (point 4 of #702). Moved to CFactory#704. The poll settles the
  stage about 10 minutes after PFactory's list first shows the result.
- So the PR says `Closes #702`. Decided by the manager on the owner's pre-approval of 2026-12-23.

## Alternatives rejected

- Pick the advice by walking the history for a stopped run with no id: it missed
  cases and could name a task that is not there. One conditional sentence needs
  no walk.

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
- The sentence also follows a 409 for a task that is running. It says to delete
  only a task that is not running.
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
  `test_a_409_for_a_run_never_sent_says_what_to_do`,
  `test_a_409_after_the_card_text_changed_says_what_to_do`,
  `test_a_409_after_an_unnamed_run_says_what_to_do`,
  `test_a_test_is_not_re_run_on_the_source_from_before_a_rebuild`.
- O4: `test_a_code_or_plan_run_with_no_id_is_never_marked`,
  `test_a_lost_answer_does_not_advise_deleting`,
  `test_an_older_test_is_not_recovered_past_an_unnamed_one`.

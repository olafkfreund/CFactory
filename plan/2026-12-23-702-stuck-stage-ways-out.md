---
status: approved
issue: 702
spec: spec/2026-12-23-702-stuck-stage-ways-out.md
tiers:
  1: "heavy - concurrency: a new path that discards an upstream session"
  2: "heavy - concurrency: a stop state ends without any factory answer"
  3: "heavy - concurrency: which stopped run is re-run, and advice to delete a task"
  4: "light - docstring, tool description and one guide section"
  5: "light - reruns the recorded model, no code"
reviewers:
  - agy (plan)   # second provider checks the no-second-run and no-hidden-run claims
  - agy (diff)   # independent check of the mark and discard paths
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/routes_cards.py
  - tests/test_card_stage_no_id.py
  - tests/test_card_stage_actions.py
  - tests/test_card_stage_rerun.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-23-702-stuck-stage-ways-out.md
  - spec/2026-12-23-702-stuck-stage-ways-out.md
  - plan/2026-12-23-702-stuck-stage-ways-out.md
dependencies: []
---

# Plan: ways out for card stages that are still stuck after #700

Self-contained. Line numbers are `dev` at 7e606c1. CFactory only: no new
setting, dependency, table, route or status. The repo has no changelog; the
guide and the two API descriptions are the documentation.

Rules to keep (from #696 and #700): a mark never hides a live run; no stage runs
twice in parallel; no green card from a result that is not its own; a re-run
says it tested the earlier snapshot; a `plan` or `code` run is never marked.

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

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a plan from before #673 is stopped | `test_a_plan_sent_before_673_is_discarded_by_its_ref`, `test_a_plan_sent_before_the_fix` | pre-merge |
| O2 a test run with no id can be marked after the wait | `test_a_test_run_with_no_id_is_marked_only_after_the_wait`, `test_a_run_with_no_task_id_is_marked_after_the_wait` | pre-merge |
| O3 the answer says what to do | `test_a_run_with_no_id_says_what_to_do`, `test_a_refused_recover_says_what_to_do`, `test_a_409_for_a_run_never_sent_says_what_to_do`, `test_a_409_after_the_card_text_changed_says_what_to_do`, `test_a_409_after_an_unnamed_run_says_what_to_do`, `test_a_test_is_not_re_run_on_the_source_from_before_a_rebuild` | pre-merge |
| O4 no mark for code or plan, no delete advice after a lost answer, no older re-run | `test_a_code_or_plan_run_with_no_id_is_never_marked`, `test_a_lost_answer_does_not_advise_deleting`, `test_an_older_test_is_not_recovered_past_an_unnamed_one` | pre-merge |

## Steps

Test command, from the repo root:
`pytest <files> -o "pythonpath=apps/backend tests"`, with a temporary `HOME`
and no xdist.

1. `card_intake.py:717` `_session_id`: add `or attempt.get("ref")` and say in
   the docstring that before #673 only `ref` held it. In
   `tests/test_card_stage_rerun.py`, `test_a_plan_sent_before_the_fix`: the
   "never named" case becomes "only ref" and both cases now stop (it asserted
   the old behaviour). Add the `ref` test to the new
   `tests/test_card_stage_no_id.py`.
   red: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py -k
   "before_673 or before_the_fix"` fails before the code change.
   Verify: both files pass.
   Deps: none
   Traps: `_discard_plan` must keep its GET before the discard.
   Skills: none
2. `card_intake.py:1475` `_mark_blocker`: put the `relay is None`, 404 and
   status checks under `if reason != "no_upstream_id":`; the wait below stays
   for every case. In `tests/test_card_stage_actions.py`,
   `test_a_run_with_no_task_id_is_never_marked` becomes
   `..._is_marked_after_the_wait` (it asserted the #696 rule this replaces).
   Add the early and late mark test to the new file, and one test with a `code`
   and a `plan` case that are never marked. It ages the first stop, so only the
   service check can refuse.
   The new file starts with `# ruff: noqa: F811`, as `test_card_stage_agent.py`.
   red: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_actions.py
   -k "marked_only_after_the_wait or is_marked_after_the_wait"` fails before
   the code change.
   Verify: the three test files pass;
   `test_a_stop_that_was_not_sent_is_never_marked` is unchanged and passes.
   Deps: none
   Traps: the service check stays first.
   Skills: none
3. `card_intake.py`: add `_NO_ID_HELP` (one sentence per service) above
   `_relay_stop` (:1496). In `stop_stage`, after the relay branches (:1658):
   `if reason == "no_upstream_id": detail = detail or
   _NO_ID_HELP.get(str(entry.get("service")))`.
   Above `_send_again`, add the constant `_TEST_BY_HAND` (". " plus the sentence
   of design 4, without the final dot) and `_tfactory_said(refused)`: it returns
   ` (TFactory: <detail[:500]>)` when the body is an object with a text
   `detail`, else nothing. In `_send_again`:
   - `earlier is None`: `_tfactory_said(refused) + _TEST_BY_HAND`.
   - rebuilt since: the existing reason `+ _TEST_BY_HAND`.
   - Recover not ok: `_rerun_refusal(result)`, plus `_TEST_BY_HAND` only when
     `status_code` is 200 or 409.

   In `_stopped_test`, at an attempt with no `upstream_id`, return None when it
   has `dispatched_at`; else go on. Add the message and older-run tests to the
   new file, and one assert to the rebuild test in `test_card_stage_rerun.py`.
   red: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py -k
   "what_to_do or unnamed or before_a_rebuild"` fails before the code change.
   Verify: `tests/test_card_stage_no_id.py` passes (20 cases) and
   `tests/test_card_stage_rerun.py` passes.
   Deps: 1, 2
   Traps: status 0, 5xx and a lost ingest answer add no advice. No walk through
   history that only picks the advice.
   Skills: none
4. `mcp.py:526` (`cfactory_stop_card_stage` description) and
   `routes_cards.py:578` (stop docstring): a mark also applies when there is no
   task id. `docs/guides/planning-board.md`, "Stopping a plan" (:376), "Marking
   a run ended" (:392), "Sending a stopped or marked test again" (:421): the new
   answers, the no-id mark, what to check after a plan approved during a stop, and that PFactory's events do not reach a `plan`
   stage.
   Verify: read the diff; `pytest tests/test_card_stage_actions.py`.
   Deps: 2, 3
   Traps: none
   Skills: none
5. Rerun `model-cfactory-card-lifecycle` (`factory verify`, never by hand) so
   the ledger matches the new `card_intake.py`.
   Verify: `pytest tests/test_card_lifecycle_model.py`.
   Deps: 3
   Traps: the three `test_gate_*` tests fail as "stale" until this step;
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails in a copy without
   the real history, also on `dev`.
   Skills: none

## Tests

The whole backend suite in 4 parts, no xdist. Expected: all pass after step 5.
No frontend change.

## Rollback

Revert the commit. No stored data changes shape. A stage already marked stays
`stopped` with `marked_ended`, which the old code reads.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` with the code of dev → 18 failed, 161 passed
- 1: 821056f
- 2 red: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` with the code of dev → 18 failed, 161 passed
- 2: 821056f
- 3 red: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` with the code of dev → 18 failed, 161 passed
- 3: 821056f
- 1: `pytest` over the whole of tests/ in four parts, before step 5 → 2575 passed, 1 skipped, 4 failed (three stale gates that step 5 clears; test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev on this machine too)
- 4: docs/guides/planning-board.md
- 4: apps/backend/cfactory/mcp.py
- 5: acb5f6b
- 5: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 179 passed
- O2: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 179 passed
- O3: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 179 passed
- O4: `pytest tests/test_card_stage_no_id.py tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 179 passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] the advice to delete a task can point at a live or unrelated one => fixed (2900711)
- agy-plan r1 F2 a step names a variable that does not exist => fixed (2900711)
- agy-plan r1 F3 no plan case for the rule that only a test is marked => fixed (2900711)
- agy-plan r1 F4 the design and the step differ on status codes => fixed (2900711)
- agy-plan r1 F5 a refused test with a changed card text has no next step => fixed (2900711)
- agy-plan r1 F6 the tier of step 3 is too low => fixed (2900711)
- agy-plan r2: 2 findings
- agy-plan r2 F1 the reason of TFactory is missing after a rebuild => rejected: that branch keeps its own, more exact reason, and two reasons would read as two problems
- agy-plan r2 F2 a blank reason would print an empty bracket => fixed (apps/backend/cfactory/card_intake.py)
- agy-diff r1: 3 findings
- agy-diff r1 F1 a Recover answer of 200 that is not JSON also gets the advice => rejected: the sentence only advises deleting a task that is not running, so it stays right
- agy-diff r1 F2 a test changes a field that cards do not have => fixed (tests/test_card_stage_no_id.py)
- agy-diff r1 F3 six cases pass without the change => rejected: they guard behaviour that must not change; the red run counts them as passing

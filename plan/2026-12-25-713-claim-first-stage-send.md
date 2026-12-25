---
status: approved
issue: 713
spec: spec/2026-12-25-713-claim-first-stage-send.md
tiers:
  1: "heavy — concurrency and money: the lock that stops a second paid build or test run"
  2: "standard — local button state with a new test"
  3: "light — one guide paragraph"
  4: "light — records one model check run, no code"
reviewers:
  - agy (plan)   # second provider on a heavy concurrency change
  - agy (diff)   # independent check of the claim and its expiry
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/issue_import.py
  - tests/test_card_stage_claim.py
  - tests/test_card_poll_settle.py
  - tests/test_orphaned_dispatch.py
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/PlanningBoard.tsx
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/cardStageSending.test.tsx
  - apps/frontend-web/src/cardStop.test.tsx
  - apps/frontend-web/src/cards.test.tsx
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-25-713-claim-first-stage-send.md
  - spec/2026-12-25-713-claim-first-stage-send.md
  - plan/2026-12-25-713-claim-first-stage-send.md
dependencies: []
---

# Plan: a stage is sent once

CFactory, branch `fix/713-stage-sent-once` off `dev`. The PR says `Closes #713`.

## Why

A first stage send writes nothing before the upstream call. A second press,
another operator, MCP or another replica sends it again. `run` is already
protected because it queues first.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Every send claims the stage in one locked write before the upstream call. The
  entry must match the `status`, `run_id` and `revision` the caller read.
- A first send records a `queued` attempt with `claimed_at`, `pressed: true` and
  `revision: 0`. The answer's write makes the revision 1.
- `_advance` never sends a `pressed` entry. A stage the sequence had already
  queued gets no mark, so a later event still sends it again, as before.
- Everything that decides the card status or the next send from stage statuses
  reads them through `_answered`, so a lost press never hides a failed or
  stopped attempt.
- The claim lapses after the existing 15 s. A retry keeps the `run_id`.
- While the send is out the refusal is `stage_already_running`. After it, an old
  caller gets the existing "superseded" answer.
- Issue sync reads the same way: a lost first press does not count as a
  dispatch, so the issue still moves the card. The run may exist upstream, as
  before this change.
- A `queued` `pressed` entry reads as the attempt before it, so a lost press
  does not keep a card from `done` and does not hide an earlier refusal.
- A lost press is sent again by a press, or by editing or re-promoting a `ready`
  card (unchanged behaviour). Never by an event. This holds for a single press,
  not for a stage that `run` had queued.
- A stop of a lost press says it may be running.
- Buttons: the pressed one reads `<label>…` with `aria-busy`; all stage buttons
  of that card are disabled until the answer.
- No new table, column, setting or dependency. No changelog: the repo has none.

Known limits, accepted: the upstream may hold a send whose answer was lost, so a
later press can duplicate it; the test `409` recovery (#700) can outlast 15 s; a
dead process leaves the stage `queued` until a person presses or stops it, and
the board has no Stop for a queued stage (MCP or REST only; a board control would
be a follow-up issue). A lost send of a stage that `run` had queued is sent
again by a later completion event once the claim lapses. The stage record never takes the lost run's result.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 While a send is unanswered, further requests are refused and send nothing | test_a_second_press_during_the_first_send_sends_nothing, test_a_caller_that_read_the_card_before_the_claim_sends_nothing | pre-merge |
| O2 A dead process does not block the stage | test_a_claim_left_by_a_dead_process_lapses | pre-merge |
| O3 A completion event does not send a lost press | test_an_event_does_not_send_a_press_that_got_no_answer | pre-merge |
| O4 The buttons show the running request and take no second press | cardStageSending.test.tsx, `tsc --noEmit` (boards return the promise) | pre-merge |
| O5 A lost press does not hold the card back | test_a_press_that_got_no_answer_does_not_hold_back_the_verdict, test_a_press_with_no_answer_leaves_the_earlier_attempt_standing, test_a_lost_press_does_not_hide_a_stop_from_another_stage_s_verdict, test_a_lost_press_does_not_hide_a_stop_from_the_sequence | pre-merge |

## Steps

Line numbers are for `dev` at 770361c, where the planner's trial of this change
passed. #715, #716 and #717 change the same file: rebase by hand and keep these
edits local.

1. Claim every send. Add the tests first and see them fail.
   - New `tests/test_card_stage_claim.py`: the tests named above, and
     `test_a_stop_on_a_press_with_no_answer_says_it_may_be_running` and
     `test_a_stalled_claim_on_a_first_send_sends_nothing`. Every test that loses
     a press first asserts that it left a `queued`, `pressed` entry (and O2 that
     it is refused before 15 s and keeps the `run_id`), so none passes on code
     that writes no claim. Also
     `test_a_lost_first_press_does_not_stop_the_issue_from_moving_the_card`,
     `test_a_lost_press_does_not_change_what_a_settled_stage_makes_the_card`
     (`_fields_after_stop` and `_polled_status`) and
     `test_a_lost_earlier_press_does_not_hold_back_the_sequence` (`_claim`).
     It imports the
     fixtures of `test_card_stage_actions.py` (file-level `noqa: F811`) and acts
     during the upstream request through a mock transport hook. PFactory's plan
     door is `/api/plan/sessions/ingest-text`.
   - `apps/backend/cfactory/card_intake.py`:
     - `_send` (line 992): call `_claim(store, card, stage, {"service":
       action.target_service, **identity}, advancing)`. Keep `entry` as read
       before the claim: `_send_again` needs it. Drop `queued and` from the
       `_send_window_over` check (line 1040).
     - `_claim` (line 2033): new arguments `claim` and `advancing`. In the
       mutate, after `_sending`, refuse when `status`, `run_id` or `revision`
       differ from what `card` saw, for every send. When not queued, build
       `_merge_run(entry, {**claim, "status": QUEUED, "detail": None,
       "pressed": True})`, return None if that is None, and set `revision` 0.
       Set `claimed_at`, write, and always return the written card.
     - New `_answered(runs)`: a `queued` `pressed` entry reads as
       `{**history[0], "history": history[1:]}` (newest first; the older
       attempts stay, `_reported_unsent` reads them), or as `{}` when there is
       no history. Apply it in:
       - `_fields_after_stop`, the poll settle's record-to-status mapping
         (`_polled_status`) and `apply_status`'s `status_for`;
       - the stop check in `apply_status`'s `mutate`;
       - `_write_runs`: its stop and `_holds_refused` checks;
       - `_advance`: take every stage status (in flight, stopped, failed, next
         queued) from `_answered(_runs(card))`. It then never picks a lost
         press;
       - `_claim`: `_sequence_blocks(_answered(runs), stage)`.
   - `apps/backend/cfactory/issue_import.py`, `_entered_the_factory`: replace
     `bool(card.stage_runs)` with
     `any(_answered(card.stage_runs or {}).values())` (`_answered` leaves `{}`
     for a first press, so `bool` of the dict is not enough). Import `_answered`
     from `card_intake`.
   - `apps/backend/cfactory/card_intake.py`, continued:
     - `_reserve_stop`: for a `pressed` queued entry the detail is "stopped; the
       send got no answer, check the factory for a run".
   - `tests/test_card_poll_settle.py`, `test_a_stalled_claim_sends_nothing`: the
     fake `_claim` takes `*args, **kwargs`.
   - `tests/test_orphaned_dispatch.py`: those tests need two sends to reach
     upstream, which now needs a lapsed claim. Add an autouse fixture setting
     `_STOP_RELAY_GRACE_S` to 0 and drop the same line and `monkeypatch`
     argument from `test_the_losing_send_leaves_its_upstream_id`.

   → verify by:
   ```bash
   pytest -q -o pythonpath=apps/backend tests/test_card_stage_claim.py tests/test_card_stage_actions.py tests/test_orphaned_dispatch.py tests/test_card_poll_settle.py tests/test_issue_import.py
   ```
   Deps: none
   Traps: temporary `HOME`; `_merge_run` returns None under a stop relay; CI runs ruff (statement and argument limits) and mypy strict on changed files.
   Skills: none

2. Buttons. `CardStageActions` in `apps/frontend-web/src/CardParts.tsx`: keep
   `sending` state, set it on click and clear it when `onStage` settles.
   `onStage` is typed `Promise<void>` (also in `CardBody`); `runStage` never
   rejects. `PlanningBoard.tsx` and `BacklogView.tsx` return `runStage(...)`
   instead of `void`. New `cardStageSending.test.tsx`; the no-op `onStage` in
   `cardStop.test.tsx` and `cards.test.tsx` becomes async.

   → verify by: `npm test && npx tsc --noEmit -p .` in `apps/frontend-web`
   Deps: none
   Traps: temporary `HOME`; an old `node_modules` (vitest 3) fails on `z.object().loose`, so run `npm ci`.
   Skills: none

3. `docs/guides/planning-board.md`, section "Idempotency" (line 497): narrow
   "by a retry" to a retry after a recorded answer. Add the claim, its 15 s
   lapse, the `409` exception, what sends a lost send again (single press and
   `run` differ), and how to clear
   one that did reach the factory (`cfactory_stop_card_stage`).

   → verify by: `grep -n "claimed on the card" docs/guides/planning-board.md`
   Deps: 1
   Traps: none
   Skills: none

4. Model check: `card_intake.py` is covered by `model-cfactory-card-lifecycle`.
   After the code commit run `factory verify run model-cfactory-card-lifecycle`
   and commit `verify/ledger.tsv` and `verify/history.tsv`.

   → verify by: `pytest -q -o pythonpath=apps/backend tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: it records the current commit, so commit the code first. `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on the unchanged tree in the trial copy.
   Skills: none

## Post-merge

None.

## Tests

The step commands. All pass except, before step 4, the three stale-evidence
tests of `test_card_lifecycle_model.py`.

## Rollback

Before reverting, find card stages with status `queued` and `pressed: true`.
For each, look in the factory for a run, then clear it with
`cfactory_stop_card_stage`. Then revert. A stage left behind is an ordinary
queued entry to the old code, which may send it on a later event: a paid run
nobody asked for. Old replicas still running during the rollout have the same
exposure (the chart default is one replica).

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_card_stage_claim.py tests/test_card_stage_actions.py tests/test_orphaned_dispatch.py tests/test_issue_import.py` on dev → 16 failed, 164 passed
- 1: `pytest tests/test_card_stage_claim.py tests/test_card_stage_actions.py tests/test_orphaned_dispatch.py tests/test_issue_import.py` → 180 passed
- 1: `pytest tests` in four parts → 2797 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, fails here on dev too)
- 2 red: `npx vitest run cardStageSending.test.tsx cardStop.test.tsx cards.test.tsx` on dev → 1 failed, 122 passed
- 2: `npx vitest run`, `npx tsc --noEmit`, `npm run lint` and `npm run build` in apps/frontend-web → 385 passed, 0 errors
- 3: docs/guides/planning-board.md
- 4: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_stage_claim.py` → passed within the 180
- O2: `pytest tests/test_card_stage_claim.py` → passed within the 180
- O3: `pytest tests/test_card_stage_claim.py` → passed within the 180
- O4: `npx vitest run cardStageSending.test.tsx` → passed within the 385
- O5: `pytest tests/test_card_stage_claim.py` → passed within the 180

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] lost press hides a stop from the status guards => fixed (apps/backend/cfactory/card_intake.py: apply_status's mutate and _write_runs read _answered; tests/test_card_stage_claim.py::test_a_lost_press_does_not_hide_a_stop_from_another_stage_s_verdict fails without it)
- agy-plan r1 F2 [blocker] lost press stops or misleads _advance and _sequence_blocks => fixed (apps/backend/cfactory/card_intake.py: _advance and _claim read _answered; tests/test_card_stage_claim.py::test_a_lost_press_does_not_hide_a_stop_from_the_sequence and ::test_a_lost_earlier_press_does_not_hold_back_the_sequence)
- agy-plan r1 F3 _answered drops older history, so _reported_unsent can lose a dispatch => fixed (plan/2026-12-25-713-claim-first-stage-send.md Step 1 says it keeps history[1:]; test_a_press_with_no_answer_leaves_the_earlier_attempt_standing asserts it)
- agy-plan r1 F4 lost-press tests must assert the claim so they fail on old code => fixed (tests/test_card_stage_claim.py: the _lose helper asserts queued and pressed; plan Step 1 says so)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the test helper during_send is never used => fixed (removed from tests/test_card_stage_claim.py)

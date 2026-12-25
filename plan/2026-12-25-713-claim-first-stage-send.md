---
status: draft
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
- The claim lapses after the existing 15 s. A retry keeps the `run_id`.
- While the send is out the refusal is `stage_already_running`. After it, an old
  caller gets the existing "superseded" answer.
- The status mappings read a `queued` `pressed` entry as the attempt before it,
  so a lost press does not keep a card from `done` and does not hide an earlier
  refusal.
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
| O5 A lost press does not hold the card back | test_a_press_that_got_no_answer_does_not_hold_back_the_verdict, test_a_press_with_no_answer_leaves_the_earlier_attempt_standing | pre-merge |

## Steps

Line numbers are for `dev` at 770361c, where the planner's trial of this change
passed. #715, #716 and #717 change the same file: rebase by hand and keep these
edits local.

1. Claim every send. Add the tests first and see them fail.
   - New `tests/test_card_stage_claim.py`: the tests named above. It imports the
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
     - `_advance` (line 2020): return the card when the next queued entry has
       `pressed`.
     - New `_answered(runs)`: a `queued` `pressed` entry reads as `history[0]`
       (newest), or is dropped. Apply it first in `_fields_after_stop`, in the
       record-to-status mapping of the poll settle, and in `apply_status`'s
       `status_for`.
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
   pytest -q -o pythonpath=apps/backend tests/test_card_stage_claim.py tests/test_card_stage_actions.py tests/test_orphaned_dispatch.py tests/test_card_poll_settle.py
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

## Review triage

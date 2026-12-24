---
status: approved
issue: 700
spec: spec/2026-12-24-700-plan-stop-test-rerun.md
tiers:
  1: "heavy - concurrency: a new confirmed stop that discards an upstream session"
  2: "heavy - concurrency: starts an upstream run again; a wrong settle hides a live run"
  3: "standard - board button and chip with click-through tests"
  4: "light - one guide section"
  5: "light - reruns the recorded model, no code"
reviewers:
  - agy (plan)   # second provider checks the no-second-run and no-hidden-run claims
  - agy (diff)   # independent check of the discard and recover paths
files:
  - apps/backend/cfactory/actions.py
  - apps/backend/cfactory/card_intake.py
  - tests/test_card_stage_rerun.py
  - tests/test_card_stage_actions.py
  - tests/cards_harness.py
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/cardStop.test.tsx
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-24-700-plan-stop-test-rerun.md
  - spec/2026-12-24-700-plan-stop-test-rerun.md
  - plan/2026-12-24-700-plan-stop-test-rerun.md
dependencies: []
---

# Plan: stop a plan stage, send a stopped test again

CFactory, branch off `dev`. The PR says `Closes #700` and names what stays open.

A plan stop sends nothing, so the stage stays `stopping`. A test sent again after
a stop or mark gets TFactory's 409. PFactory has a discard route and TFactory has
a Recover route; CFactory uses neither here.

PFactory (`origin/dev` 2f8f4bb0) answers `POST /api/plan/sessions/ingest-text`
and `GET /api/plan/sessions/{sid}` with the session: `session_id`, `status`, no
`task_id`. CFactory stores `upstream_id` from `task_id`, so no plan attempt has
one. TFactory (`origin/dev` 420ddeda) answers ingest with `task_id` and
`workspace_project_id`, and Recover with `data.recovered`, `data.autoRestarted`
and `data.autoRestartError`.

Decisions, all decided by the manager on the owner's pre-approval of 2026-12-23:

- Plan id: `_send` stores `upstream_id` from `session_id` for `pfactory`. An
  older attempt has only `listed_id`, which is the session id. `_session_id`
  reads `upstream_id`, then `listed_id`. It is used for plan attempts only.
- Plan stop: `GET /api/plan/sessions/{sid}`, then `POST .../discard` with
  `{"actor": "cfactory", "reason": "Stopped from CFactory: run <run_id> of
  <card>"}`.
  - A failed GET, or a body without a non-empty text `status`, sends nothing:
    `upstream_unconfirmed`, and no `steps` in the relay.
  - `approved`, `emitted`, or a discard 409: `upstream_refused`. The stage goes
    back to `dispatched`.
  - 2xx: stopped. Anything else: `upstream_unconfirmed`.
  - A plan run is still never marked.
- Test ingest 409: call `POST /api/tasks/{project:spec}/recover` for the newest
  attempt TFactory named (entry, then `history`). It must be `stopped`,
  `marked_ended`, or a re-run that ended `failed`; have `upstream_id` and
  `upstream_project`; have the same `repository_id`; and have the same
  `spec_sha` or none.
- No Recover when the `code` stage (entry or `history`) was dispatched after the
  attempt's `snapshot_at`, else `dispatched_at` (`_built_since`).
- Recover counts only with `data.recovered` and `data.autoRestarted`. The new
  entry keeps the old ids and has a new `run_id`, `reran: true`, the old
  `spec_sha` and `snapshot_at`.
- The re-run says what it tested. `detail` holds "TFactory re-ran the earlier
  task: its spec and source are those of that run", plus "whether the card's
  text changed since then was not recorded" when there is no `spec_sha`. It
  survives a result, a stop, a refused stop, a mark and a late result that a
  person takes: `_merge_run`, `_release_stop` and `stop_stage` are the only
  writers, and each adds it back (`_noted`).
- The stage chip shows `re-ran the earlier snapshot` for `reran`.
- A refused Recover leaves the attempt `failed` as today, with TFactory's
  `autoRestartError` or `detail`.
- A `reran` entry is settled by an event only after the timeline has an event of
  the same service, task id and project (when the event names one), updated at
  or after `dispatched_at`, and not phase `worker`. Heartbeats
  (`worker_progress`) never enter the timeline. Until then the card status reads
  the stage as running.
- A `plan` slice whose task id is an earlier attempt's session is skipped
  (`_stale`). `card_scope` drops most such events; this covers a card where a
  stage entry has `ref` equal to the card's key.
- New entry keys in the JSON only: `spec_sha`, `reran`, `snapshot_at`. No column,
  route, tool, table or setting.
- Stays open, goes on the issue: a run without a task id; a plan attempt with
  neither `upstream_id` nor `listed_id`; TFactory tasks that are `triaged` or
  `triaged_empty`, left active by a dead process, or left `pending` by a Recover
  that did not start the planner; a second plan settles by poll only, because
  the card keeps the first session's key (read in the code, not changed); and
  the rest of the spec's Risks.

Lifecycle model transitions: `plan` `stopping` to `stopped` on a confirmed
discard, and back to `dispatched` on refusal. `test` redispatch after `stopped`
or a mark now reaches `dispatched` through Recover. No new status.

## Done when

Backend tests are in `tests/test_card_stage_rerun.py` (45 cases).

| Outcome | Proven by | When |
|---|---|---|
| O1 a plan stage is stopped and planned again | `test_stopping_a_plan_discards_the_pfactory_session`, `test_a_plan_keeps_the_session_id_pfactory_answers`, `test_a_plan_stuck_stopping_from_before_can_be_stopped_now`, `test_a_plan_sent_before_the_fix`, `test_a_plan_stop_without_an_answer_stays_stopping`, `cardStop.test.tsx` | pre-merge |
| O2 held, accepted or unread sessions are kept | `test_a_plan_pfactory_is_working_on_is_not_stopped`, `test_an_accepted_plan_is_never_discarded`, `test_a_session_whose_status_cannot_be_read_is_not_discarded`, `test_a_failed_read_that_names_a_status_discards_nothing` | pre-merge |
| O3 re-send through Recover, no second run | `test_a_marked_test_is_sent_again_with_tfactorys_recover`, `test_a_live_run_tfactory_will_not_recover_stays_refused_and_is_retried_later`, `test_a_recover_that_started_nothing_is_not_a_dispatch`, `test_a_409_with_no_stopped_attempt_is_not_recovered` | pre-merge |
| O4 no old result, no old spec | `test_the_old_runs_result_does_not_settle_the_re_run`, `test_only_the_re_runs_own_report_settles_it`, `test_a_report_from_before_the_re_run_does_not_settle_it`, `test_a_worker_heartbeat_does_not_settle_the_re_run`, `test_changed_criteria_are_not_answered_by_an_old_run`, `test_a_test_is_not_re_run_on_the_source_from_before_a_rebuild`, `test_a_poll_settles_the_re_run`, `test_only_a_stopped_attempt_of_the_same_repository_is_recovered`, `test_a_discarded_sessions_late_event_does_not_fail_the_new_plan`, `test_an_old_sessions_event_is_skipped_where_the_card_owns_the_whole_key` | pre-merge |
| O5 the earlier snapshot is visible | `test_a_re_runs_result_keeps_the_note`, `test_a_stopped_re_run_keeps_the_note`, `test_a_refused_stop_of_a_re_run_keeps_the_note`, `test_a_verdict_arriving_during_a_refused_stop_keeps_the_note`, `test_a_marked_re_run_keeps_the_note`, `test_a_re_run_says_when_a_change_of_text_was_not_recorded`, `cardStop.test.tsx` chip cases | pre-merge |

## Steps

Run backend tests from the repo root with a temporary `HOME` and
`-o "pythonpath=apps/backend tests"`.

1. Plan stop. Tests first: the plan cases of `tests/test_card_stage_rerun.py`
   (it imports the fixtures of `test_card_stage_actions.py`).
   - `tests/cards_harness.py`: `Upstream` answers `/api/plan/sessions...` with
     `{"session_id": "task-7", "status": "ingested"}` when no body was given.
     Other doors keep `{"task_id": "task-7"}`.
   - `actions.py`, beside `PF_SESSION_PROCESS`: `PF_SESSION`,
     `PF_SESSION_DISCARD`.
   - `card_intake.py`: `_send` reads `session_id` for `pfactory`. Add
     `_session_id`. `_relay_stop` drops the `upstream_stop_unsupported` return,
     takes the plan's id from `_session_id`, and returns `_discard_plan(...)`
     for `pfactory`. Add `_PLAN_ACCEPTED` and `_discard_plan` before
     `stop_stage`, with a `shortcut:` comment on the read-then-discard gap.
     Quote the id with `quote(sid, safe="")`.
   - `test_card_stage_actions.py`: four tests relied on a plan stop sending
     nothing (`test_stopping_a_running_plan_holds_the_rest_of_the_sequence`,
     `test_an_unsent_stop_is_not_audited_as_succeeded`,
     `test_a_stop_landing_during_a_completion_event_is_not_overwritten`,
     `test_a_completion_that_read_the_card_before_a_stop_still_settles_it`).
     Make the discard (or the GET, for the audit test) answer 503.
   red: `HOME=$(mktemp -d) python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_card_stage_rerun.py -k "plan or session"`
   Verify: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py`.
   Deps: none
   Traps: `ok` on the stop's audit entry must stay false when nothing was
   discarded.
   Skills: none
2. Test re-run. Tests first: the remaining cases.
   - `card_intake.py`, `_send`: `_relay_dispatch` sets `identity["spec_sha"]`
     for `Stage.TEST` before `execute_action`; on 409 `_send_again` calls
     `_stopped_test`, `_built_since` and `_rerun_test`, then takes `spec_sha`
     and `snapshot_at` of the earlier attempt and sets `reran`. Add
     `_rerun_refusal` to the failure reason and `_rerun_note` to `detail`.
     Endpoint `RECOVER_ENDPOINT`, ref from `task_ref`.
   - `_noted`, used by `_merge_run` (same attempt, `detail` written), and by
     `_release_stop` and the `ended` branch of `stop_stage`, which write past
     `_merge_run`.
   - `_settle`: add `_reported_since` and `_stale(item, stage, entry)`; skip a
     stale entry when not `polled`.
   - `apply_status`: the card status reads a stale dispatched stage as
     `running`.
   red: `HOME=$(mktemp -d) python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_card_stage_rerun.py -k "re_run or recover or note or old"`
   Verify: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py
   tests/test_card_poll_settle.py tests/test_card_poll_shared_id.py
   tests/test_card_intake.py tests/test_card_refused_stage.py
   tests/test_card_stage_agent.py tests/test_tfactory_task_ref.py
   tests/test_mcp.py tests/test_dispatch_receipt.py
   tests/test_event_attempt_order.py tests/test_fleet_propagation.py
   tests/test_investigation_guards.py tests/test_scoped_reads.py
   tests/test_ratchet_test_bar.py`.
   Deps: 1
   Traps: the history search must pass over `failed` attempts without an id (a
   refused Recover). `entry` is the one read before `_claim`.
   Skills: none
3. Web. `CardParts.tsx`: `running` no longer skips `plan` (drop the comment);
   `unconfirmed` still does. The plan confirm text is "The PFactory session is
   discarded. Planning again starts a new one." The stage chip adds
   " · re-ran the earlier snapshot" when `run.reran === true`. `api.ts`:
   `reran: z.boolean().optional()` in `StageRunSchema` (typing; the schema keeps
   unknown keys, so no test fails without it). `cards.ts`: remove
   `upstream_stop_unsupported`. `cardStop.test.tsx`: move `["plan",
   "dispatched"]` to the "offers a stop" table, add `["plan", "stopping"]`, the
   confirm text test and the chip tests.
   Verify: in `apps/frontend-web`, `npx vitest run`, `npx tsc --noEmit -p .`,
   `npm run lint`, `npm run format:check`.
   Deps: 1
   Traps: `CardParts.tsx` and `cards.ts` are not prettier-clean on `dev`; do not
   format them whole. Run `npm ci` first; an old `node_modules` with zod 3 fails.
   Skills: none
4. `docs/guides/planning-board.md`: the stop section names **Stop plan**; new
   "Stopping a plan"; in "Marking a run ended" replace the plan bullet and the
   "Sending the test again" text, name the chip, and drop the last line about no
   plan button. The repo has no changelog; `openapi.yaml` does not describe
   these routes.
   Deps: 2
   Traps: none
   Skills: none
5. Rerun `model-cfactory-card-lifecycle` (`factory verify`, never by hand) so the
   ledger matches the new `card_intake.py`.
   Verify: `pytest tests/test_card_lifecycle_model.py`.
   Deps: 2
   Traps: the three `test_gate_*` tests fail as "stale" until this step;
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails in a copy without
   the real history, also on `dev` on this machine.
   Skills: none

## Tests

- Backend: the files of steps 1, 2 and 5, then all of `tests`.
- Web: step 3.

## Rollback

Revert the merge commit. The keys `spec_sha`, `reran` and `snapshot_at` are
ignored by the old code. A discarded PFactory session stays discarded; a re-run
goes on in TFactory.

## Deviations

## Evidence

- 1 red: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` with the code of dev → 40 failed, 118 passed
- 1: 43e17b0
- 1: `pytest` over the whole of tests/ in four parts, before step 5 → 2554 passed, 1 skipped, 4 failed (three stale gates that step 5 clears; test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev on this machine too)
- 2 red: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` with the code of dev → 40 failed, 118 passed
- 2: 43e17b0
- 3 red: `npx vitest run src/cardStop.test.tsx` with the code of dev → 7 failed, 33 passed
- 3: `npm test` → 373 passed
- 3: `npm run typecheck`, `npm run lint`, `npm run format:check` and `npm run build` → no errors
- 4: docs/guides/planning-board.md
- 5: 711aff6
- 5: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 158 passed
- O2: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 158 passed
- O3: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 158 passed
- O4: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py` → 158 passed
- O5: `npx vitest run src/cardStop.test.tsx` → 40 passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] a plan attempt has no session id, so the stop discards nothing => fixed (13b6d10)
- agy-plan r1 F2 [blocker] a finished stage does not visibly say that an earlier snapshot was tested => fixed (13b6d10)
- agy-plan r1 F3 a worker event could settle a live re-run => rejected: the code already skips it; tests added
- agy-plan r1 F4 a session with an unreadable status is discarded => fixed (13b6d10)
- agy-plan r1 F5 a fourth test relies on a plan stop that stays stopping => fixed (13b6d10)
- agy-plan r1 F6 the wording for a change that was not recorded is not in the outcomes => fixed (13b6d10)
- agy-plan r2: 3 findings
- agy-plan r2 F1 a third writer drops the note when a person takes a late result => fixed (apps/backend/cfactory/card_intake.py)
- agy-plan r2 F2 an empty status text would pass the check => fixed (apps/backend/cfactory/card_intake.py)
- agy-plan r2 F3 the spec's risk line contradicts the chip => fixed (spec/2026-12-24-700-plan-stop-test-rerun.md)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the status read sends a JSON body with a GET => fixed (apps/backend/cfactory/actions.py)
- agy-diff r1 F2 the plan says 45 test cases, the file has 47 => rejected: two cases came with the second plan review; the count is only text and the approved part stays as it is

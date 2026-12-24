---
status: draft
issue: 700
spec: spec/2026-12-24-700-plan-stop-test-rerun.md
tiers:
  1: "heavy - concurrency: a new confirmed stop that discards an upstream session"
  2: "heavy - concurrency: starts an upstream run again; a wrong settle hides a live run"
  3: "standard - board button with a click-through test"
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
  - apps/frontend-web/src/CardParts.tsx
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

Decisions, all decided by the manager on the owner's pre-approval of 2026-12-23:

- Plan stop (`pfactory`, has `upstream_id`): `GET /api/plan/sessions/{sid}`, then
  `POST .../discard` `{"actor": "cfactory", "reason": "Stopped from CFactory: run
  <run_id> of <card>"}`. A failed GET sends nothing (`upstream_unconfirmed`, and
  no `steps` in the relay). Status `approved` or `emitted`, or a discard 409, is
  `upstream_refused` (the stage goes back to `dispatched`). 2xx is stopped. Any
  other answer is `upstream_unconfirmed`. A plan run is still never marked.
- Test ingest 409: call `POST /api/tasks/{project:spec}/recover` for the newest
  attempt TFactory named (entry, then `history`), only if it is `stopped` or
  `marked_ended`, has `upstream_id` and `upstream_project`, has the same
  `repository_id`, and its `spec_sha` is the same or absent. A re-run that
  ended `failed` qualifies too.
- No Recover when the `code` stage (entry or `history`) was dispatched after the
  attempt's `snapshot_at`, else `dispatched_at` (`_built_since`).
- Recover counts only with `data.recovered` and `data.autoRestarted`. The new
  entry keeps the old ids, has a new `run_id`, `reran: true`, the old
  `spec_sha`, `snapshot_at`, and the detail "TFactory re-ran the earlier task:
  its spec and source are those of that run" (`_rerun_note`), kept on `done` and
  `failed`.
- A refused Recover leaves the attempt `failed` as today, with TFactory's
  `autoRestartError` or `detail`.
- A `reran` entry is settled by an event only after its service reported at or
  after `dispatched_at`, for its task id, `worker` heartbeats not counted. This
  also covers a stop of a re-run. A `plan` slice of an earlier attempt's session
  is skipped too (`_stale`). While stale, the card status reads that stage as
  running.
- New entry keys in the JSON only: `spec_sha` (test), `reran`, `snapshot_at`. No column, route,
  tool, table or setting.
- A run without a task id stays open (the factory accepted it). So do TFactory
  tasks that are `triaged`/`triaged_empty`, left active by a dead process, or
  left `pending` by a Recover that did not start the planner. The spec's Risks
  list the rest; they go on the issue.
- Lifecycle transitions: `plan` `stopping` to `stopped` on a confirmed discard,
  and back to `dispatched` on refusal; `test` redispatch after `stopped`/mark now
  reaches `dispatched` through Recover. No new status.

## Done when

Backend tests are in `tests/test_card_stage_rerun.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 a plan stage is stopped and planned again | `test_stopping_a_plan_discards_the_pfactory_session`, `test_a_plan_stuck_stopping_from_before_can_be_stopped_now`, `test_a_plan_stop_without_an_answer_stays_stopping`, `cardStop.test.tsx` | pre-merge |
| O2 held or accepted sessions are kept | `test_a_plan_pfactory_is_working_on_is_not_stopped`, `test_an_accepted_plan_is_never_discarded` | pre-merge |
| O3 re-send through Recover, no second run | `test_a_marked_test_is_sent_again_with_tfactorys_recover`, `test_a_live_run_tfactory_will_not_recover_stays_refused_and_is_retried_later`, `test_a_recover_that_started_nothing_is_not_a_dispatch`, `test_a_409_with_no_stopped_attempt_is_not_recovered` | pre-merge |
| O4 no old result, no old spec | `test_the_old_runs_result_does_not_settle_the_re_run`, `test_changed_criteria_are_not_answered_by_an_old_run`, `test_a_test_is_not_re_run_on_the_source_from_before_a_rebuild`, `test_only_a_stopped_attempt_of_the_same_repository_is_recovered`, `test_a_worker_heartbeat_does_not_settle_the_re_run`, `test_a_discarded_sessions_late_event_does_not_fail_the_new_plan` | pre-merge |

## Steps

Run backend tests with a temporary `HOME` and
`-o "pythonpath=apps/backend tests"`.

1. Plan stop. Tests first: the plan cases of `tests/test_card_stage_rerun.py`
   (it imports the fixtures of `test_card_stage_actions.py`).
   - `actions.py`, beside `PF_SESSION_PROCESS`: `PF_SESSION`,
     `PF_SESSION_DISCARD`.
   - `card_intake.py`: `_relay_stop` drops the `upstream_stop_unsupported`
     return, checks `upstream_id` first, then returns `_discard_plan(...)` for
     `pfactory`. Add `_PLAN_ACCEPTED` and `_discard_plan` before `stop_stage`,
     with a `shortcut:` comment on the read-then-discard gap. Quote the id with
     `quote(sid, safe="")`.
   - `test_card_stage_actions.py`: three tests expected a plan stop to send
     nothing (`test_stopping_a_running_plan_holds_the_rest_of_the_sequence`,
     `test_an_unsent_stop_is_not_audited_as_succeeded`,
     `test_a_stop_landing_during_a_completion_event_is_not_overwritten`). Make
     the discard (or the GET, for the audit test) answer 503.
   Verify: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py`.
   Deps: none
   Traps: `ok` on the stop's audit entry must stay false when nothing was
   discarded.
   Skills: none
2. Test re-run. Tests first: the remaining cases.
   - `card_intake.py`, `_send`: `_relay_dispatch` sets `identity["spec_sha"]` for
     `Stage.TEST` before `execute_action`; on 409 `_send_again` calls
     `_stopped_test` and `_rerun_test(...)`, then takes `spec_sha` of the
     earlier attempt and `reran`. Add `_rerun_refusal` to the failure reason and
     `_rerun_note` to `detail`, `_built_since`, `snapshot_at`. Endpoint `RECOVER_ENDPOINT`, ref from `task_ref`.
   - `_settle`: add `_reported_since` and `_stale(item, stage, entry)`; skip a
     stale entry when not `polled`; keep the note on a re-run's result.
   - `apply_status`: the card status reads a stale dispatched stage as
     `running`.
   Verify: `pytest tests/test_card_stage_rerun.py tests/test_card_stage_actions.py
   tests/test_card_poll_settle.py tests/test_card_intake.py tests/test_mcp.py
   tests/test_dispatch_receipt.py tests/test_event_attempt_order.py`.
   Deps: 1
   Traps: the history search must pass over `failed` attempts without an id (a
   refused Recover). `entry` is the one read before `_claim`.
   Skills: none
3. Web. `CardParts.tsx`: `running` no longer skips `plan` (drop the comment);
   `unconfirmed` still does. The plan confirm text is "The PFactory session is
   discarded. Planning again starts a new one." `cards.ts`: remove
   `upstream_stop_unsupported`. `cardStop.test.tsx`: move `["plan",
   "dispatched"]` to the "offers a stop" table, add `["plan", "stopping"]` and
   the confirm text test.
   Verify: in `apps/frontend-web`, `npx vitest run`, `npx tsc --noEmit -p .`,
   `npm run lint`.
   Deps: 1
   Traps: `CardParts.tsx` is not prettier-clean on `dev`; do not format it whole.
   `npm ci` if `jsdom` is missing.
   Skills: none
4. `docs/guides/planning-board.md`: the stop section names **Stop plan**; new
   "Stopping a plan"; in "Marking a run ended" replace the plan bullet and the
   "Sending the test again" text, and drop the last line about no plan button.
   The repo has no changelog; `openapi.yaml` does not describe these routes.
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

Revert the merge commit. The keys `spec_sha` and `reran` are ignored by the old
code. A discarded PFactory session stays discarded; a re-run goes on in TFactory.

## Deviations

## Evidence

## Review triage

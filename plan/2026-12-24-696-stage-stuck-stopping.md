---
status: approved
issue: 696
spec: spec/2026-12-24-696-stage-stuck-stopping.md
tiers:
  1: "heavy - concurrency: new writes on a stop state"
  2: "standard - board control with a click-through test"
  3: "light - one guide section"
  4: "light - reruns the recorded model, no code"
reviewers:
  - agy (plan)   # second provider checks the mark rule against the no-second-run claim
  - agy (diff)   # independent check of the concurrency and audit writes
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/routes_cards.py
  - apps/backend/cfactory/mcp.py
  - tests/test_card_stage_actions.py
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/PlanningBoard.tsx
  - apps/frontend-web/src/cardStop.test.tsx
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-24-696-stage-stuck-stopping.md
  - spec/2026-12-24-696-stage-stuck-stopping.md
  - plan/2026-12-24-696-stage-stuck-stopping.md
dependencies: []
---

# Plan: a person can end a stage that stays "stopping"

CFactory, branch off `dev`. The PR says `Closes #696`.

A stop TFactory answers with 404 or not at all leaves the stage `stopping`; a late
`done` then writes `stopped` and the test cannot be sent again. The existing stop
route gets `mark_ended`, a person's word that the run is over.

Decisions, all decided by the manager on the owner's pre-approval of 2026-12-23:

- One optional strict boolean `mark_ended` on the stop route and MCP tool.
  A present value that is not a real boolean (also `null`) is refused on both,
  before anything is read or sent. Same
  scope, access check and run identity. No new route, tool, table or setting.
- A `stopping` run: the stop is sent again first. 2xx is a normal stop. 409, 401,
  500 and other error answers are never marked. A mark is for `tfactory` runs
  only, and needs a stop that was really sent: 404 at once, or a real attempt
  with no answer (status 0, 502, 503, 504) 15 minutes after the first stop
  request. It writes `stopped` with `marked_ended`.
- Nothing sent is never "no answer": no task id, send window over, or a refusal
  inside `execute_action` before sending (status 0 without `steps`).
- A run with no task id can therefore stay `stopping` for good. Only a report
  ends it. Follow-up.
- A `stopped` run with `ended`: the stage takes that `done` or `failed`, after the
  15 s relay grace, with nothing sent. Outcome `ended`.
- `dispatched` or `queued` with `mark_ended`: refused `not_stopping`.
- Audit rule: a write that sets `marked_ended` records `mark_card_stage_ended`
  in the same transaction, `ok` true, status code 0, never pending. That is the
  mark, and taking `done` or `failed` on any `stopped` stage, marked or not. A
  relayed stop keeps its `stop_card_stage` entry; it is `ok` false after a mark.
  `finish_stop` is called only for a pending `stop_card_stage` entry.
- `stuck` stays ignored, and a report alone never turns a stopped run `done`.
- A terminal report after a mark is stored as `ended`, so it can still be taken.
  The write keeps `status: stopped`. A later report writes nothing.
- REST refuses with 422 (`StrictBool`). MCP does not check types against the tool
  schema. So MCP passes the raw value on, and `card_ops.stop_card_stage` checks
  `type(mark_ended) is not bool`. It raises `InvalidMarkEndedError`. The tool
  answers `reason: "invalid_mark_ended"`, like `invalid_agent`. Reading such a
  value as `false` would stop a live run.
- A mark must not look like a confirmed stop. The status stays `stopped`. The
  stored `marked_ended` tells them apart:
  - the `stopped` answer has `detail: "marked ended, not confirmed"`;
  - the notice shows that text;
  - the card chip of a `stopped` marked stage adds it;
  - the confirm text says the factory did not confirm the end and the run may
    still go on.
  A confirmed stop has no `detail` and reads as before.
- A 409 refusal sets `stop_requested_at` to null. This holds for a released
  `dispatched` entry and for a retry that stays `stopping`. The next stop starts
  a new 15 minutes. A retry's 409 does not bump the revision again.
- The fallback to `stop_relay_at` applies only when the key is absent. A null
  value does not fall back.
- "Attempted" means the `steps` key is present: `"steps" not in relay` blocks a
  mark. An empty list counts as attempted (`execute_action` returns `[]` when the
  first request raises). Do not test it for truth.
- Taking a result starts no queued stage; the person presses its button.
- No run beside a marked one: TFactory answers 409 to a second ingest. `code` and
  `plan` have no such guarantee here, so they are not marked without a report.
- The lifecycle gains two transitions, only on an explicit `mark_ended` request by
  a write-scope caller (MCP included): `stopping` to `stopped` unconfirmed, and
  `stopped` to `done`/`failed`. The model has no stops.
- Sending the test again after a mark usually fails (TFactory 409 while the
  workspace exists). The PR and guide say so and name TFactory's Recover. The PR
  keeps `Closes #696` (a person can get the card out of the state) and names the
  follow-ups: a re-run from CFactory, and `plan` or no-task-id runs that can stay
  `stopping` for good.

## Done when

Backend tests are in `tests/test_card_stage_actions.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 a person marks a stuck test stage stopped | `test_after_a_404_a_person_marks_the_test_stopped`, `test_without_an_answer_the_mark_waits_and_then_applies`, `test_a_stop_stored_before_the_change_counts_from_its_relay` | pre-merge |
| A mark never reads as confirmed | `test_after_a_404_a_person_marks_the_test_stopped`, `test_a_confirmed_stop_does_not_answer_as_marked`, `cardStop.test.tsx` | pre-merge |
| A 409 restarts the 15 minutes | `test_a_refused_stop_restarts_the_15_minutes` | pre-merge |
| O1 only a sent stop counts | `test_a_run_with_no_task_id_is_never_marked`, `test_a_stop_that_was_not_sent_is_never_marked`, `test_status_0_counts_only_for_an_attempted_request`, `test_an_error_answer_is_never_marked`, `test_a_run_the_factory_refuses_to_stop_is_never_marked` | pre-merge |
| O2 a person takes the reported result, audited | `test_a_late_done_counts_as_stopped_until_a_person_takes_it`, `test_a_report_after_a_mark_is_kept_for_a_person_to_take`, `test_taking_a_result_starts_no_queued_stage_but_run_does` | pre-merge |
| O3 no second run, exact run only | `test_a_code_run_is_not_marked_without_the_factory`, `test_the_mark_needs_a_stop_first_and_the_exact_run`, `test_an_alive_marked_run_does_not_get_a_second_beside_it`, `test_a_result_is_not_taken_while_the_stop_may_be_on_its_way` | pre-merge |
| O4 REST, MCP, board | `test_rest_refuses_a_mark_that_is_not_a_boolean`, `test_mcp_marks_with_the_same_rule`, `test_mcp_refuses_a_mark_that_is_not_a_boolean`, `cardStop.test.tsx` | pre-merge |

## Steps

1. Backend, tests first. In `tests/test_card_stage_actions.py` add the #696
   section (30 cases; the file goes from 81 to 111).
   red: `python -m pytest -q -o pythonpath=apps/backend tests/test_card_stage_actions.py`
   (on the old code: 21 failed, 90 passed).
   Then:
   - `card_intake.py`: `_MARK_ENDED_AFTER_S = 15 * 60`.
   - `_reserve_stop(..., mark_ended)`: the `ended` and `not_stopping` rows.
     `stop_requested_at` is kept across retries. Read it as
     `entry.get("stop_requested_at", entry.get("stop_relay_at"))`.
   - `_mark_blocker(entry, reason, relay)`, in this order: not `tfactory`;
     `relay is None` (nothing sent); 404 allows; status not 0/502/503/504 or no
     `steps`; less than 15 minutes.
   - `_settle`: on a marked entry without `ended`, store `ended` with
     `status: STOPPED`.
   - `stop_stage(..., mark_ended)`: no mark on `upstream_refused`; returns
     `marked` and outcome `ended`. A `stopped` answer for a marked entry
     sets `detail` to `marked ended, not confirmed`. `_confirm_stop` takes
     `on_update` and extra fields. `_fields_after_stop` is shared with
     `_release_stop`.
   - `_release_stop`: clear `stop_requested_at`. For a retry that was already
     `stopping`, write only that.
   - `card_ops.stop_card_stage`: `InvalidMarkEndedError` check first, then pass
     `mark_ended`. Audit kind by `marked_ended`.
     A mark does not make the stop's entry `ok`.
   - `routes_cards.py`: `mark_ended: StrictBool = False` and the docstring.
   - `mcp.py`: property and description; pass `args.get("mark_ended", False)`;
     map the new error.
   Verify: `python -m pytest -q -o pythonpath=apps/backend tests/test_card_stage_actions.py tests/test_card_poll_settle.py tests/test_mcp.py tests/test_board_parity.py`.
   Deps: none
   Traps: the mark's audit write must be in the store's transaction
   (`on_update`). `_relay_due` must hold before a result is taken. `_merge_run`
   drops an update to a stopped entry without a stop status. A second report must
   not bump the revision.
   Skills: none
2. Web: `api.ts` (`ended`, `marked_ended`, outcome `ended`, `mark_ended`), `cards.ts` (flag,
   `not_stopping` text, `ended` notice, a `stopped` notice that shows `detail`),
   `CardParts.tsx`:
   - **Mark <stage> ended** with **Confirm ended** for a `stopping` test, or a
     `stopped` code or test with `ended`;
   - the confirm text names the reported result, or warns that the factory did
     not confirm the end and the run may still go on;
   - the chip of a `stopped` stage with `marked_ended` adds
     `marked ended, not confirmed`.
   `BacklogView.tsx` and `PlanningBoard.tsx` pass the flag. Add 13 cases to
   `cardStop.test.tsx` (20 to 33; 8 of the 33 fail on the old code).
   Do not run prettier on whole files other than `api.ts`:
   the others are not prettier-clean on `dev`.
   Verify: in `apps/frontend-web`, `npx vitest run` and `npx tsc --noEmit -p .`.
   Deps: 1
   Traps: none
   Skills: none
3. `docs/guides/planning-board.md`: section "Marking a run ended". The repo has no
   changelog, and `openapi.yaml` does not describe the stop route.
   Deps: 1
   Traps: none
   Skills: none
4. Rerun `model-cfactory-card-lifecycle` (`factory verify`, never by hand) so the
   ledger matches the new `card_intake.py`. If `fix/tf1718-completion-order`
   merged first, rebase and rerun.
   Verify: `pytest tests/test_card_lifecycle_model.py`.
   Deps: 1
   Traps: the three `test_gate_*` tests fail as "stale" until this step.
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails in a copy without
   git, also on the old code.
   Skills: none

## Tests

- Backend, with a temporary `HOME`: the files in steps 1 and 4.
- Web: step 2.

## Rollback

Revert the merge commit. Extra entry keys (`stop_requested_at`, `marked_ended`)
are ignored by the old code. A stage already marked stays `stopped` or `done`.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_card_stage_actions.py` with the code of dev → 21 failed, 90 passed
- 1: aaaf8f7
- 1: `pytest tests` in four parts → 2510 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails the same way on dev on this machine)
- 2: `npm test` in apps/frontend-web → 366 passed; typecheck, lint and format check clean
- 3: docs/guides/planning-board.md
- 4: `factory verify run model-cfactory-card-lifecycle` → holds
- 4: 2e1cf3a
- O1: `pytest tests/test_card_stage_actions.py` → 111 passed
- O2: `pytest tests/test_card_stage_actions.py` → 111 passed
- O3: `pytest tests/test_card_stage_actions.py` → 111 passed
- O4: `pytest tests/test_card_stage_actions.py` → 111 passed; `npm test` → 366 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] high `intent/2026-12-24-696-stage-stuck-stopping.md:40`, `spec/2026-12-24-696-stage-stuck-stopping.md:25`, `plan/2026-12-24-696-stage-stuck-stopping.md:41,55`: Contradict => fixed (1edd726)
- agy-plan r1 F2 medium `plan/2026-12-24-696-stage-stuck-stopping.md:79-80`, `apps/backend/cfactory/card_ops.py:1066-1104`, `apps/backend/cfactory/audit.py:478-481`: Audit handling for ta => rejected: the tried code already writes the right audit kind and ok value; the rule is now in the plan and tested
- agy-plan r1 F3 medium `plan/2026-12-24-696-stage-stuck-stopping.md:74-75`, `apps/backend/cfactory/card_intake.py:601-606,1437-1461`: Two concrete traps in `_settle` when storing `ended` => fixed (1edd726)
- agy-plan r1 F4 low `plan/2026-12-24-696-stage-stuck-stopping.md:39,81-82`: REST vs MCP strict-boolean parity gap. `routes_cards.py` uses `StrictBool = False` (422 on `"true"` or `1`), w => fixed (1edd726)
- agy-plan r2: 4 findings
- agy-plan r2 F1 [blocker] high spec/2026-12-24-696-stage-stuck-stopping.md:60-63, plan/2026-12-24-696-stage-stuck-stopping.md:61-63,127: MCP silently treats any non-boolean `mark_ended` (such as ` => fixed (9d310c4)
- agy-plan r2 F2 medium spec/2026-12-24-696-stage-stuck-stopping.md:25-27,46,69-72, plan/2026-12-24-696-stage-stuck-stopping.md:122-125,134-139: A mark on a `stopping` test stage hides th => fixed (9d310c4)
- agy-plan r2 F3 medium plan/2026-12-24-696-stage-stuck-stopping.md:114-115, spec/2026-12-24-696-stage-stuck-stopping.md:40-41: `_release_stop` (`apps/backend/cfactory/card_intake.py:1459 => fixed (9d310c4)
- agy-plan r2 F4 low plan/2026-12-24-696-stage-stuck-stopping.md:48,118: Step 1 specifies "status not 0/502/503/504 or no `steps`", but `execute_action` (`apps/backend/cfactory/actions.py => fixed (9d310c4)
- agy-diff r1: 1 finding
- agy-diff r1 F1 low `apps/frontend-web/src/CardParts.tsx:282-290`: The cancel button in `StopControl` always reads `"Keep running"`, including when `markEnded` is set on a `stopped` stag => fixed (b2e8a87)

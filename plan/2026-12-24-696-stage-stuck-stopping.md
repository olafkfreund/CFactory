---
status: draft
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

- One optional strict boolean `mark_ended` on the stop route and MCP tool. Same
  scope, access check and run identity. No new route, tool, table or setting.
- A `stopping` run: the stop is sent again first. 2xx is a normal stop. 409, 401,
  500 and other error answers are never marked. 404, or no answer (status 0, 502,
  503, 504, or no task id) 15 minutes after the first stop request, writes
  `stopped` with `marked_ended`, for `tfactory` runs only.
- A `stopped` run with `ended`: the stage takes that `done` or `failed`, after the
  15 s relay grace, with nothing sent. Outcome `ended`.
- `dispatched` or `queued` with `mark_ended`: refused `not_stopping`.
- Audit kind `mark_card_stage_ended`; the relayed stop's entry stays `ok` false.
- `stuck` stays ignored, and a report alone never turns a stopped run `done`.
- A terminal report after a mark is stored as `ended` (status stays `stopped`), so
  it can still be taken.
- Taking a result starts no queued stage; the person presses its button.
- No run beside a marked one: TFactory answers 409 to a second ingest. `code` and
  `plan` have no such guarantee here, so they are not marked without a report.
- The lifecycle gains two transitions, only on an explicit `mark_ended` request by
  a write-scope caller (MCP included): `stopping` to `stopped` unconfirmed, and
  `stopped` to `done`/`failed`. The model has no stops.
- Sending the test again after a mark usually fails (TFactory 409 while the
  workspace exists). The PR and guide say so and name TFactory's Recover. The PR
  keeps `Closes #696` (a person can get the card out of the state) and names the
  follow-ups: a re-run from CFactory, and stuck `plan` or no-task-id runs.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a person marks a stuck test stage stopped | `test_after_a_404_a_person_marks_the_test_stopped`, `test_without_an_answer_the_mark_waits_and_then_applies` | pre-merge |
| O2 a person takes the factory's reported result | `test_a_late_done_counts_as_stopped_until_a_person_takes_it`, `test_a_report_after_a_mark_is_kept_for_a_person_to_take`, `test_taking_a_result_starts_no_queued_stage_but_run_does` | pre-merge |
| O3 no second run, exact run only | `test_a_code_run_is_not_marked_without_the_factory`, `test_the_mark_needs_a_stop_first_and_the_exact_run`, `test_an_alive_marked_run_does_not_get_a_second_beside_it`, `test_a_result_is_not_taken_while_the_stop_may_be_on_its_way`, `test_an_error_answer_is_never_marked` | pre-merge |
| O4 REST, MCP, board, audit | `test_mcp_marks_with_the_same_rule`, `cardStop.test.tsx` | pre-merge |

## Steps

1. Backend, tests first. In `tests/test_card_stage_actions.py` append the #696
   section (17 cases) and see the mark cases fail. Then:
   `card_intake.py`: `_MARK_ENDED_AFTER_S = 15 * 60`; `_reserve_stop(..., mark_ended)`
   with the `ended` and `not_stopping` rows and `stop_requested_at`;
   `_mark_blocker` (takes the relay, for its status code); `_settle` stores
   `ended` on a marked entry; `stop_stage(..., mark_ended)` returns `marked` and outcome
   `ended`; `_confirm_stop` takes `on_update` and extra fields;
   `_fields_after_stop` shared with `_release_stop`.
   `card_ops.stop_card_stage`: pass `mark_ended`, audit kind by `marked_ended`,
   a mark does not make the stop's entry `ok`.
   `routes_cards.py`: `mark_ended: StrictBool = False` and the docstring.
   `mcp.py`: property and description; only `is True` counts.
   Verify: `pytest -o pythonpath=apps/backend tests/test_card_stage_actions.py tests/test_card_poll_settle.py tests/test_mcp.py`.
   Deps: none
   Traps: the audit write for the mark must be in the store's transaction
   (`on_update`); the grace (`_relay_due`) must hold before a result is taken.
   Skills: none
2. Web: `api.ts` (`ended`, outcome `ended`, `mark_ended`), `cards.ts` (flag,
   `not_stopping` text, `ended` notice), `CardParts.tsx` (**Mark <stage> ended**
   with **Confirm ended** for a `stopping` test, or a `stopped` code or test with
   `ended`, whose confirm text names that result),
   `BacklogView.tsx` and `PlanningBoard.tsx` (pass the flag), and five cases in
   `cardStop.test.tsx`. Do not run prettier on whole files other than `api.ts`:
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

## Review triage

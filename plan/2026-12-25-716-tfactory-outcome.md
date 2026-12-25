---
status: approved
issue: 716
tiers:
  1: "standard - new mapping rule used by the event and poll paths, with regression tests"
  2: "light - guide text and two OpenAPI fields, plus the generated contract"
reviewers:
  - agy (plan) # a second view on the status rewrite before code
  - agy (diff) # a provider other than the implementer
files:
  - plan/2026-12-25-716-tfactory-outcome.md
  - apps/backend/cfactory/status_taxonomy.py
  - apps/backend/cfactory/models.py
  - apps/backend/cfactory/adapters/tfactory.py
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/card_intake.py
  - tests/test_tfactory_outcome.py
  - openapi.yaml
  - apps/frontend-web/src/api-contract.json
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: a verify that did not pass is not shown as done

## Why

TFactory keeps the status `triaged` or `triaged_empty` when a verify fails or tests nothing.
It says so only in `outcome` and `halt_reason`. CFactory reads neither, so the card is `done`
and the test stage passed. Checked on CFactory `dev`: 19 of the 32 new tests fail there.

What is sent (TFactory `origin/dev` c683f04d, `agents/triager.py` and `workspace_status.py`):

| status | outcome |
|---|---|
| `triaged` | `success`; `failure` (no evidence, product failed, zero tests, delivery failed, source suite, token ceiling, identity mismatch, verify Job failed); `empty` (zero tests with a stated reason); `human_review` (dependency review, conflicting criteria) |
| `triaged_empty` | `empty`; `failure`; `human_review` is not reachable |
| `triager_failed`, `failed`, `planner_failed`, `gen_functional_failed`, `generated_empty`, `evaluator_failed`, `stuck` | `failure` |

AIFactory and PFactory send no `outcome` (read in their `completion.py`), but both can send
`halt_reason`; it is now kept in their slices and timeline, and their status is unchanged. The hub contracts
package in Factory defines no `outcome` or `halt_reason`; only TFactory's own schema names
`outcome`. TFactory's list route carries `outcome` when the run recorded `verdicts_count`,
never `halt_reason`.

## Proposed outcome

- **O1.** A completion event whose outcome is not `success` shows the test stage as failed and
  the card as blocked, with the reason.
- **O2.** A polled list row with such an outcome does the same, without a reason, for a test
  stage CFactory dispatched. For other cards a poll updates the work item only.
- **O3.** Events and rows without `outcome` behave as before.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- One rule, `verify_status(status, outcome)`, rewrites the status where it enters: the
  `CompletionEvent` model (TFactory events only) and the TFactory poll adapter. Every consumer already reads status
  through the taxonomy (card status, stage settle, work item, header counts, copilot
  anomalies, `taskState.ts`), so none of them changes.
- `failure` or unknown gives `verify_failed`, `empty` gives `verify_failed_empty`,
  `human_review` gives `verify_failed_attention`. Each reads as failed and not as done.
- Only a finished status (`triaged`, `triaged_empty`, other done words) or `generated_empty`
  is rewritten. Failed, stuck and running statuses stay as sent.
- The card stage detail becomes `<status>: <halt_reason>` (tooltip on the stage chip).
  `outcome` and `halt_reason` are kept in the slice's `extra`.
- A poll never turns the same task's `verify_failed*` back to a done status or to
  `generated_empty` (the list sends no outcome for it). A listed `verify_failed*` is held too:
  a row without `phase` would otherwise drop the event's phase and reason. The list leaves
  out the gates only the event applies. A re-run shows a running status first, or sends an event.
  The same task means the same `task_id` and, when both slices name one, the same
  `extra.project_id`: one id in two TFactory projects is two tasks.
- A poll can settle the test stage as done before the failure event arrives (more than the
  10 minute poll grace). An event whose status is `verify_failed*` then fails the `done` test
  record, with the reason (`late_fail` in `_settle`, set by `apply_status`). Only a TFactory event
  whose `task_id` is the record's `upstream_id` or `listed_id`, and whose `project_id` is empty
  or the record's `upstream_project`, does this. A done write-back confirmed in between is not
  undone.
- Another task or project on the same key leaves a done test done. Its report still replaces the work
  item's TFactory slice, and `card_scope.scoped_item` returns the unfiltered item when the card
  has its own evidence for the key. So `status_for` in `apply_status` reads such a slice as the
  record's own `completed` when the test record is `done`, was dispatched (has `upstream_id` or
  `listed_id`), and the slice's `task_id` or `extra.project_id` is not the record's. A slice
  with no project is not the record's either. This is the #715 way for the plan stage, with the record's word in place of an empty
  status: an empty TFactory slice would hand the card to the code or plan slice. A failed or
  running record is left as on `dev`.
- Limit, stated in the guide: when TFactory lists one id in two projects on one key, the
  adapter names neither (`TFactoryAdapter.list_items`, #672). A polled report then does not
  move a done test, the task's own included. The work item can show the other project's
  `verify_failed*` (the hold cannot tell them apart) until a running status or an event.
- A late failure event of the same task does block it. A re-delivery with an `id` already
  recorded is dropped by the store and changes nothing.
- TFactory's `/ws/events` is subscribed too (`upstream_ws.parse_upstream_message`), and it drops
  `outcome`. It stays unchanged: those frames are the web server's task states (`in_progress`,
  `ai_review`, `human_review`, `backlog`, `queued`, `failed` and the like), with no `outcome`.
  The triager, which sets `triaged` and `triaged_empty`, sends nothing on that socket (read in
  TFactory at b1b7a5bf, `server/websockets/events.py`, `services/agent_service.py`, `agents/`).
- Limit, stated in the guide: if a re-run of a failed task is never polled as running and its
  pass event is lost, the card is `done` while the work item stays `verify_failed`.
- Running a failed verify again: TFactory refuses to re-run a `triaged` or `triaged_empty`
  task (`rerun_spec`), and a second ingest of the same spec id answers 409. The way is: delete
  the task in TFactory (its report is lost), then press **Test**. It costs a new verify. An
  `empty` run with a stated skip reason stays empty unless the cause changes.
- Limit, stated in the guide: until TFactory first reports on that new run, the work item
  still holds the old `verify_failed*` slice. An event of another stage in that window fails
  the new attempt with the old reason. The attempt stays `failed` even if TFactory then passes;
  only the card status follows the pass. A `failed` slice already does this on `dev`. Telling
  the old report from a new polled one needs a report time the slice does not carry, so it is
  not solved here.
- Limit, stated in the guide: polling moves only a test stage CFactory dispatched. A card
  verified through the AIFactory handoff stays as it was if the event is lost, often `done`, and
  **Test** may be refused there (it needs a done Code record).
- Limit, stated in the guide: a lost `generated_empty` event leaves that status polling as before.
- Limits, stated in the guide: a lost event leaves no reason; and if the event is lost, a run
  stopped only by an event-side gate can still poll as passed.
- Existing cards: no migration. A card already `done` stays `done` and a closed issue stays
  closed. A listed task's work item changes to failed on the next poll, and then
  a later event of any stage on that work item blocks the card (it is the card's own task). **Test** is refused on
  such a card (`stage_already_complete`), so it cannot be re-tested from the card: delete the
  task in TFactory and start the test there.
- After the stage: a blocked card is not `done`, so no done write-back follows. The issue state
  is written only when a person confirms it (`card_ops.confirm_issue_state`).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a failed, empty or needs-review verify blocks the card with its reason | `tests/test_tfactory_outcome.py::test_a_failed_verify_blocks_the_card_and_says_why`, `test_a_late_failure_event_fails_a_polled_done_test` | pre-merge |
| O2 a polled failure blocks the card and a poll does not undo it | `test_a_polled_failure_blocks_the_card`, `test_a_poll_does_not_undo_a_failed_verify`, `test_a_poll_does_not_undo_a_failed_generated_empty` | pre-merge |
| A done test is not moved by another task or project | `test_a_late_failure_of_another_task_leaves_a_done_test`, `test_another_projects_polled_failure_leaves_a_done_test`, `test_another_projects_failed_verify_is_not_held` | pre-merge |
| O3 no outcome, no change | `test_an_event_without_outcome_behaves_as_before`, the existing card tests | pre-merge |

## Steps

The tried diff is in the task's `cf716.patch`; the steps below are complete without it.

1. Code and test. Add `tests/test_tfactory_outcome.py`, see it fail, then:
   - `status_taxonomy.py`: add `verify_status(status, outcome)` at the end. Return `status`
     unless `outcome` is not None and not `"success"`, and the status is
     (`is_done` and not `is_failure_or_stuck`) or `generated_empty`. Map as in Design.
   - `models.py` `CompletionEvent`: add `outcome` and `halt_reason` (both optional). A
     non-string outcome becomes `"unknown"`; `halt_reason` is cut to 500 characters, a
     non-string is dropped. An after-validator applies `verify_status` when the service is
     TFactory.
   - `adapters/tfactory.py` `_normalize`: apply `verify_status(status, row.get("outcome"))`
     before `result` is computed.
   - `store.py`: add both names to `_ANNOTATION_FIELDS`. Add
     `_hold_failed_verify(service, existing, new_slice)` and call it in `upsert_snapshot`
     before the TFactory project block: same TFactory task id, `extra.project_id` not different
     (a missing one matches), existing status starts
     `verify_failed`, new status is done, `generated_empty` or `verify_failed*`, then keep the
     existing status and phase. A helper,
     because an inline `if` breaks ruff's branch limit there.
   - `card_intake.py` `_settle`, the `is_failure_or_stuck` branch: append `halt_reason` to the
     detail when the slice's `extra` has an `outcome`. Add `late_fail` to
     `_settle` (`CompletionEvent | None = None`) and a helper `_late_failure(event, entry)`: a
     `done` TEST entry is not skipped when the event's task and project match it (see Design).
     `apply_status` passes the event when its service is TFactory and its status starts
     `verify_failed`.
   - `card_intake.py`: add `_other_tasks_test(item, entry)` (see Design). In `apply_status.status_for`, after the
     `_stale` branch, add `elif stage is Stage.TEST and _other_tasks_test(item, entry)`: set the
     TFactory slice status to `_RECORD_SLICE[DONE]`. `_card_for_event` and `card_scope` stay.
   - Tests also cover another task's and project's late failure (and a later code event after
     it), another project's polled failure (also with no project), a listed failure without
     `phase`, the TFactory-only rule, the hold's task id, project and phase guards and the 500
     character cap. A later event in a test needs a new `id`: `ev-code` is already used by the
     card fixtures and a repeat is dropped.
   → verify by `python -m pytest -q -o pythonpath=apps/backend tests/test_tfactory_outcome.py
   tests/test_card_*.py tests/test_cards*.py tests/test_event*.py tests/test_store*.py
   tests/test_adapters.py tests/test_status_taxonomy.py`
   Deps: none
   Traps: the timeline is re-validated as `CompletionEvent`, so the rule must be idempotent.
   Other issues (#713, #715, #717) change `card_intake.py`; keep the edit to `_settle`, its one
   call and `status_for` in `apply_status`. #717 and #715 merge first. One hunk then does not
   apply: the new `elif` in `status_for`. #715 rewrites the `if` just above it. Put the `elif`
   after #715's `seen = seen.model_copy(update={name: slice_})` line; #715's branch is for the
   plan stage only, so the two do not overlap.
   Then the manager runs the model check and records `verify/ledger.tsv` and
   `verify/history.tsv`; until then three tests in `test_card_lifecycle_model.py` report
   stale evidence.
2. Docs. `openapi.yaml` `CompletionEvent`: describe `status`, add `outcome` and `halt_reason`.
   `docs/guides/planning-board.md`: add "A verify that did not pass" before "Intake". Run
   `python scripts/dump_api_contract.py`.
   → verify by `python scripts/dump_api_contract.py --check`
   Deps: 1
   Traps: the repo has no changelog. The contract script needs `PYTHONPATH=apps/backend` and a
   temporary `HOME`.

## Tests

The command in step 1. `test_card_lifecycle_model.py::test_run_refuses_cfactory_from_outside_the_snapshot`
fails on untouched `dev` in this environment too.

## Rollback

Revert the commit. No schema or stored-data change. Without the hold, a task TFactory still lists
reads `triaged` again on the next poll, so its work item shows done. Stage records already
`failed` and cards already `blocked` stay so until a person acts. Timeline entries already
written as `verify_failed*` keep that status, and the old model ignores `outcome`/`halt_reason`.

## Deviations

## Evidence

- 1 red: `pytest tests/test_tfactory_outcome.py` on dev → 19 failed, 13 passed
- 1: `pytest tests/test_tfactory_outcome.py` → 34 passed
- 1: `pytest tests` in four parts → 2748 passed, 1 skipped, 4 failed (test_card_lifecycle_model.py: three wanted the card check rerun, done below; one fails here on dev too)
- 1: `factory verify run model-cfactory-card-lifecycle` → holds
- 2: docs/guides/planning-board.md
- 2: `python scripts/dump_api_contract.py --check` → up to date
- O1: `pytest tests/test_tfactory_outcome.py` → passed within the 34
- O2: `pytest tests/test_tfactory_outcome.py` → passed within the 34
- O3: `pytest tests/test_tfactory_outcome.py` → passed within the 34

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] another TFactory task's failure on the same key blocks a done card through the work item slice => fixed (apps/backend/cfactory/card_intake.py `_other_tasks_test`, now comparing the slice's `task_id` and `extra.project_id`; apps/backend/cfactory/store.py `_hold_failed_verify`; tests/test_tfactory_outcome.py::test_a_late_failure_of_another_task_leaves_a_done_test, ::test_another_projects_polled_failure_leaves_a_done_test, ::test_another_projects_failed_verify_is_not_held)
- agy-plan r1 F2 TFactory /ws/events drops outcome and could overwrite verify_failed with triaged => rejected: that socket carries the web server's task states (in_progress, human_review, failed, queued and the like) and the triager sends nothing on it, so no triaged or triaged_empty frame arrives and no frame carries an outcome (read in TFactory at b1b7a5bf); upstream_ws.py is unchanged and the reason is in plan/2026-12-25-716-tfactory-outcome.md Design
- agy-plan r1 F3 a listed failure row without phase wipes outcome and halt_reason => fixed (apps/backend/cfactory/store.py `_hold_failed_verify`; tests/test_tfactory_outcome.py::test_a_listed_failure_without_a_phase_keeps_the_reason)
- agy-plan r1 F4 the outcome rewrite is not limited to TFactory events => fixed (apps/backend/cfactory/models.py; tests/test_tfactory_outcome.py::test_only_tfactory_outcome_rewrites_a_status)
- agy-plan r1 F5 a re-delivered event with the same id does not block the card, against the plan's wording => fixed (plan/2026-12-25-716-tfactory-outcome.md Design)
- agy-diff r1: 3 findings
- agy-diff r1 F1 the contract check has no evidence line => fixed (plan/2026-12-25-716-tfactory-outcome.md)
- agy-diff r1 F2 an empty outcome blocks the card but drops the reason => fixed (apps/backend/cfactory/models.py, two new cases)
- agy-diff r1 F3 verify_status is missing from __all__ => fixed (apps/backend/cfactory/status_taxonomy.py)

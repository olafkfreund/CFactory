---
status: draft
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
and the test stage passed. Checked on CFactory `dev`: 16 of the 26 new tests fail there.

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
  `CompletionEvent` model and the TFactory poll adapter. Every consumer already reads status
  through the taxonomy (card status, stage settle, work item, header counts, copilot
  anomalies, `taskState.ts`), so none of them changes.
- `failure` or unknown gives `verify_failed`, `empty` gives `verify_failed_empty`,
  `human_review` gives `verify_failed_attention`. Each reads as failed and not as done.
- Only a finished status (`triaged`, `triaged_empty`, other done words) or `generated_empty`
  is rewritten. Failed, stuck and running statuses stay as sent.
- The card stage detail becomes `<status>: <halt_reason>` (tooltip on the stage chip).
  `outcome` and `halt_reason` are kept in the slice's `extra`.
- A poll never turns the same task's `verify_failed*` back to a done status or to
  `generated_empty` (the list sends no outcome for it). The list leaves
  out the gates only the event applies. A re-run shows a running status first, or sends an event.
- A poll can settle the test stage as done before the failure event arrives (more than the
  10 minute poll grace). An event whose status is `verify_failed*` then fails the `done` test
  record, with the reason (`late_fail` in `_settle`, set by `apply_status`). Only a TFactory event
  whose `task_id` is the record's `upstream_id` or `listed_id`, and whose `project_id` is empty
  or the record's `upstream_project`, does this. Another task on the same key leaves it done. A done write-back confirmed in
  between is not undone.
- Limit, stated in the guide: if a re-run of a failed task is never polled as running and its
  pass event is lost, the card is `done` while the work item stays `verify_failed`.
- Running a failed verify again: TFactory refuses to re-run a `triaged` or `triaged_empty`
  task (`rerun_spec`), and a second ingest of the same spec id answers 409. The way is: delete
  the task in TFactory (its report is lost), then press **Test**. It costs a new verify. An
  `empty` run with a stated skip reason stays empty unless the cause changes.
- Limit, stated in the guide: polling moves only a test stage CFactory dispatched. A card
  verified through the AIFactory handoff stays as it was if the event is lost, often `done`, and
  **Test** may be refused there (it needs a done Code record).
- Limit, stated in the guide: a lost `generated_empty` event leaves that status polling as before.
- Limits, stated in the guide: a lost event leaves no reason; and if the event is lost, a run
  stopped only by an event-side gate can still poll as passed.
- Existing cards: no migration. A card already `done` stays `done` and a closed issue stays
  closed. A listed task's work item changes to failed on the next poll, and then
  a later event of any stage on that work item blocks the card. **Test** is refused on
  such a card (`stage_already_complete`), so it cannot be re-tested from the card: delete the
  task in TFactory and start the test there. A late or re-delivered failure event of the same task does block it.
- After the stage: a blocked card is not `done`, so no done write-back follows. The issue state
  is written only when a person confirms it (`card_ops.confirm_issue_state`).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a failed, empty or needs-review verify blocks the card with its reason | `tests/test_tfactory_outcome.py::test_a_failed_verify_blocks_the_card_and_says_why`, `test_a_late_failure_event_fails_a_polled_done_test` | pre-merge |
| O2 a polled failure blocks the card and a poll does not undo it | `test_a_polled_failure_blocks_the_card`, `test_a_poll_does_not_undo_a_failed_verify`, `test_a_poll_does_not_undo_a_failed_generated_empty` | pre-merge |
| O3 no outcome, no change | `test_an_event_without_outcome_behaves_as_before`, the existing card tests | pre-merge |

## Steps

The tried diff is in the task's `cf716.patch`; the steps below are complete without it.

1. Code and test. Add `tests/test_tfactory_outcome.py`, see it fail, then:
   - `status_taxonomy.py`: add `verify_status(status, outcome)` at the end. Return `status`
     unless `outcome` is not None and not `"success"`, and the status is
     (`is_done` and not `is_failure_or_stuck`) or `generated_empty`. Map as in Design.
   - `models.py` `CompletionEvent`: add `outcome` and `halt_reason` (both optional). A
     non-string outcome becomes `"unknown"`; `halt_reason` is cut to 500 characters, a
     non-string is dropped. An after-validator applies `verify_status`.
   - `adapters/tfactory.py` `_normalize`: apply `verify_status(status, row.get("outcome"))`
     before `result` is computed.
   - `store.py`: add both names to `_ANNOTATION_FIELDS`. Add
     `_hold_failed_verify(service, existing, new_slice)` and call it in `upsert_snapshot`
     before the TFactory project block: same TFactory task, existing status starts
     `verify_failed`, new status is done or `generated_empty`, then keep the existing status and phase. A helper,
     because an inline `if` breaks ruff's branch limit there.
   - `card_intake.py` `_settle`, the `is_failure_or_stuck` branch: append `halt_reason` to the
     detail when the slice's `extra` has an `outcome`. Add `late_fail` to
     `_settle` (`CompletionEvent | None = None`) and a helper `_late_failure(event, entry)`: a
     `done` TEST entry is not skipped when the event's task and project match it (see Design).
     `apply_status` passes the event when its service is TFactory and its status starts
     `verify_failed`.
   - Tests also cover another task's late failure, the hold's task id and phase guards and the 500 character cap.
   → verify by `python -m pytest -q -o pythonpath=apps/backend tests/test_tfactory_outcome.py
   tests/test_card_*.py tests/test_cards*.py tests/test_event*.py tests/test_store*.py
   tests/test_adapters.py tests/test_status_taxonomy.py`
   Deps: none
   Traps: the timeline is re-validated as `CompletionEvent`, so the rule must be idempotent.
   Other issues (#713, #715, #717) change `card_intake.py`; keep the edit to `_settle` and its one call in `apply_status`.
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

## Review triage

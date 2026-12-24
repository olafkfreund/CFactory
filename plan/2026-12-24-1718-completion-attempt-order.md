---
status: approved
issue: 1718
spec: spec/2026-12-24-1718-completion-attempt-order.md
tiers:
  1: "heavy - concurrency: decides which of two deliveries becomes the verdict"
  2: "heavy - concurrency: orders two card writes"
  3: "light - two short paragraphs in the API description and one guide"
  4: "light - run the existing model check and commit its ledger lines"
reviewers:
  - agy (plan) # default plan review
  - agy (diff) # a provider other than the implementer
files:
  - intent/2026-12-24-1718-completion-attempt-order.md
  - spec/2026-12-24-1718-completion-attempt-order.md
  - plan/2026-12-24-1718-completion-attempt-order.md
  - apps/backend/cfactory/models.py
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/routes_events.py
  - apps/backend/cfactory/upstream_ws.py
  - tests/test_event_attempt_order.py
  - tests/test_card_intake.py
  - tests/test_upstream_ws.py
  - openapi.yaml
  - docs/architecture.md
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: a late event from an older attempt keeps the newer result (TFactory#1718)

A rerun reports under the same task id, and `upsert_from_event` applies events in
arrival order. A late older result replaces the newer one and moves the card.
This is outcome O5 of the TFactory#1718 epic.

A second fault is on `dev` today. The card is written after the row lock is
released. An older delivery that is stored first can write the card last.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Order by event time (`updated_at`, filled from `time`). The envelope has no
  attempt number. Reruns do not overlap (TFactory#1853). No TFactory change.
- A TFactory event is late when all of this holds. It has an `id` and a time of
  its own. It is not a worker event or a `worker_progress` heartbeat. The
  timeline holds a TFactory event with an `id` and a time of its own, not a
  worker event, with the same `task_id` and `project_id`. That time is strictly
  later (the same instant is not late) and at most 5 minutes ahead of now.
- A late event is added to the timeline only. It goes before the first entry,
  of any service, with a later time. `applied` is False: no card write, no
  sequence step, no push. `updated_at` stays. The API answers `duplicate`. A
  warning is logged.
- An event sent with no `time` and no `updated_at` takes no part, both ways. Its
  timeline entry carries `"untimed": true`. No migration. Older entries have no
  mark and keep their meaning.
- After each card write the item is read again. If a slice status or
  the timeline changed, the card is written again, at most 3 writes. No lock is
  added. Known limit: with three more events during one request the card can keep
  an older status until the next event; a warning is logged.
- Known limit: a result judged late is not resent, so it never reaches the
  slice. See the spec risks.
- Everything else applies as today.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A late older event does not replace the newer result or move the card | `tests/test_event_attempt_order.py`, the two `late_older_attempt` tests; `tests/test_card_intake.py::test_a_late_older_tfactory_result_does_not_move_the_card` | pre-merge |
| O2 Events without an order are accepted as today | `tests/test_event_attempt_order.py`: `test_events_outside_the_rule_apply_as_before`, `test_worker_idless_and_other_service_events_are_not_ordered`, `test_an_incoming_event_without_a_time_is_applied`, `test_a_stored_event_without_a_time_blocks_nothing` | pre-merge |
| O3 The card ends with the status of the stored item | `tests/test_card_intake.py::test_an_older_card_write_that_lands_last_is_redone`; `tests/test_upstream_ws.py::test_an_overtaken_relay_message_writes_the_card_again` | pre-merge |

## Steps

Write the tests of a step first and see them fail. Run tests with
`python -m pytest -q -o "pythonpath=apps/backend tests" <files>`.

1. The ordering rule.
   - `apps/backend/cfactory/models.py`, `CompletionEvent`: add a private
     `_untimed: bool = PrivateAttr(default=False)` with a read-only property
     `untimed`. In `_reconcile_timestamps`, before the backfill, set it to
     `self.time is None and self.updated_at is None`.
   - `apps/backend/cfactory/store.py`: import `timedelta`. Above
     `_apply_worker_progress` add `_CLOCK_SKEW = timedelta(minutes=5)`,
     `_UNTIMED = "untimed"`, `_entry(event)` (the JSON dump, plus
     `"untimed": True` when untimed) and `_is_older_attempt(timeline, event)`
     with the rule above. The normal timeline append uses `_entry`.
   - In `upsert_from_event`, after the writer is recorded and before
     `prev = getattr(...)`: insert a late event before the first later entry,
     log a warning, `flag_modified(row, "updated_at")`, flush, return
     `(row.to_model(), False)`. Say so in the docstring.
   - Tests: `tests/test_event_attempt_order.py` and
     `test_a_late_older_tfactory_result_does_not_move_the_card`.

   → verify by running `tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_event_ingest_idempotency.py tests/test_store.py tests/test_store_concurrency.py`
   red: `python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_event_attempt_order.py -k late_older` fails on the old code (`accepted`, and the slice is `triage_failed`).
   Deps: none
   Traps: the check stays inside the locked `_writing()` block. A stored entry
   is a JSON dict: read the mark from the dict, not from the model. Do not use
   `model_fields_set`: the backfill adds to it.
   Skills: none
2. The card follows the stored item.
   - `store.py`: add `_APPLY_ROUNDS = 3`, `_card_input(item)` (the three slice
     statuses and the timeline) and `WorkItemStore.apply_latest(item, apply)`. It calls
     `apply(item)`, reads the item again, and stops when the item is gone or that
     input is equal. After the last round it logs a warning. It returns the newest item read.
   - `routes_events.ingest_event` and `upstream_ws.handle_message`: build
     `partial(apply_status, cards, ...)` without the item, run
     `store.apply_latest` with it in the thread pool, and push the returned item.
   - Tests: the two O3 tests, the bound test, the vanished-item test and
     a test where only the timeline changed.

   → verify by running `tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_upstream_ws.py tests/test_card_stage_actions.py tests/test_card_tenant_writes.py tests/test_tenant_live.py`
   red: `python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_card_intake.py -k lands_last` fails on the old code (`blocked` instead of `in_progress`).
   Deps: 1
   Traps: do not call the work-item store inside `update_stage_runs`.
   `apply_status` itself does not change.
   Skills: none
3. `routes_events.py` (`ingest_event` docstring), `openapi.yaml` (`/api/events`
   description, which still names the old dedup key) and `docs/architecture.md`
   (WorkItem section): say that a late TFactory result is kept in the timeline
   only and answers `duplicate`, and that an event without a time is not
   ordered. The guide also says the card is read again after each write.
   → verify: read by eye. No check compares these texts with the code.
   `PYTHONPATH=apps/backend python scripts/dump_api_contract.py --check` only
   shows that no route or response shape changed.
   Deps: 2
   Traps: CI validates `openapi.yaml`. The repo keeps no changelog.
   Skills: none
4. `models.py` changed, so the card lifecycle evidence is stale. After the code
   commit run `factory verify run model-cfactory-card-lifecycle --note '<what was checked>'`
   and commit `verify/ledger.tsv` and `verify/history.tsv`
   (`docs/guides/planning-board.md`, "Updating the evidence").
   → verify by running `tests/test_card_lifecycle_model.py`
   Deps: 1, 2, 3
   Traps: history is append-only. The model does not run `_settle` or the card
   store, so it does not prove step 2.
   Skills: none

## Tests

`python -m pytest -q -o "pythonpath=apps/backend tests"` passes. In a sandbox
without a git checkout,
`tests/test_card_lifecycle_model.py::test_run_refuses_cfactory_from_outside_the_snapshot`
fails the same way on the base commit.

Trial run on a copy of the branch, 2026-12-24:

- 15 files around the change: 366 passed.
- 25 new tests: 22 in `tests/test_event_attempt_order.py`, 2 in
  `tests/test_card_intake.py`, 1 in `tests/test_upstream_ws.py`.
- The same 3 files on the old code: 9 failed, 58 passed. The rest pin what
  must not change.
- Removing any one of 23 guards makes a test fail.
- `tests/test_card_lifecycle_model.py`: 39 passed, 4 failed. One fails on the
  base too. Three say the evidence is stale, which step 4 clears.

## Rollback

Revert the commits. No data to undo: late events are ordinary timeline entries,
and the `untimed` key is ignored by the old code.

## Deviations

- 26 new tests, not 25: one more for a change of the timeline only.

## Evidence

- 1 red: `pytest tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_upstream_ws.py` with the code of dev → 10 failed, 58 passed
- 1: 4f98517
- 2 red: `pytest tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_upstream_ws.py` with the code of dev → 10 failed, 58 passed
- 2: 4f98517
- 2: `pytest tests` without the lifecycle model file → 2438 passed, 1 skipped
- 3: openapi.yaml
- 3: docs/architecture.md
- 4: e7118a5
- 4: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_upstream_ws.py` → 68 passed
- O2: `pytest tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_upstream_ws.py` → 68 passed
- O3: `pytest tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_upstream_ws.py` → 68 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] High apps/backend/cfactory/models.py:335-341 (vs plan/2026-12-24-1718-completion-attempt-order.md:37,44): Events without a `time` or `updated_at` cannot be exempted in `s => fixed (467748a007)
- agy-plan r1 F2 Medium apps/backend/cfactory/routes_events.py:86-105 and apps/backend/cfactory/card_intake.py:1759-1799 (vs spec/2026-12-24-1718-completion-attempt-order.md:20): Ordering => fixed (467748a007)
- agy-plan r1 F3 Medium apps/backend/cfactory/store.py:98-115,335,362,553 (vs plan/2026-12-24-1718-completion-attempt-order.md:52-53): Step 1 sets `row.updated_at = _now()` on a late even => fixed (467748a007)
- agy-plan r1 F4 Low plan/2026-12-24-1718-completion-attempt-order.md:25-33 (vs spec/2026-12-24-1718-completion-attempt-order.md:39-48): Real newer results can still be judged late and lo => fixed (467748a007)
- agy-plan r1 F5 Low scripts/dump_api_contract.py:302-305 (vs plan/2026-12-24-1718-completion-attempt-order.md:59-62): Step 2's verification command (`dump_api_contract.py --check`) only  => fixed (467748a007)
- agy-plan r2: 2 findings
- agy-plan r2 F1 Medium the bound of 3 writes can leave an older status => fixed (spec/2026-12-24-1718-completion-attempt-order.md)
- agy-plan r2 F2 Low two cards on one item need the timeline compared too => fixed (plan/2026-12-24-1718-completion-attempt-order.md)
- agy-diff r1: 1 finding
- agy-diff r1 F1 low the test count in the plan is one too low => fixed (plan/2026-12-24-1718-completion-attempt-order.md)

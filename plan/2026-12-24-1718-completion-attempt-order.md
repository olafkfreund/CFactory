---
status: draft
issue: 1718
spec: spec/2026-12-24-1718-completion-attempt-order.md
tiers:
  1: "heavy - concurrency: decides which of two deliveries becomes the verdict"
  2: "light - two short paragraphs in the API description and one guide"
reviewers:
  - agy (plan) # default plan review
  - agy (diff) # a provider other than the implementer
files:
  - intent/2026-12-24-1718-completion-attempt-order.md
  - spec/2026-12-24-1718-completion-attempt-order.md
  - plan/2026-12-24-1718-completion-attempt-order.md
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/routes_events.py
  - tests/test_event_attempt_order.py
  - tests/test_card_intake.py
  - openapi.yaml
  - docs/architecture.md
dependencies: []
---

# Plan: a late event from an older attempt keeps the newer result (TFactory#1718)

A rerun reports under the same task id, and `upsert_from_event` applies events in
arrival order. A late older result replaces the newer one and moves the card.
This is outcome O5 of the TFactory#1718 epic.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Order by event time (`updated_at`, filled from `time`). The envelope has no
  attempt number. Reruns do not overlap (TFactory#1853). No TFactory change.
- A TFactory event is late when it has an `id`, is not a worker event or a
  `worker_progress` heartbeat, and the
  timeline holds a TFactory event with an `id` (not a worker event), the same
  `task_id` and `project_id`, and a later time that is at most 5 minutes ahead
  of now.
- A late event is added to the timeline only, before the first later entry.
  `applied` is False: no card write, no sequence step, no push. The API answers
  `duplicate`. A warning is logged.
- Known limit: a result judged late is not resent, so it never reaches the
  slice. See the spec risks.
- Everything else, including events without a time or an id, applies as today.
- No database change and no migration.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A late older event does not replace the newer result or move the card | `tests/test_event_attempt_order.py`, the two `late_older_attempt` tests; `tests/test_card_intake.py::test_a_late_older_tfactory_result_does_not_move_the_card` | pre-merge |
| O2 Events without an order are accepted as today | `tests/test_event_attempt_order.py`, `test_events_outside_the_rule_apply_as_before` and `test_worker_idless_and_other_service_events_are_not_ordered` | pre-merge |

## Steps

1. `apps/backend/cfactory/store.py`: import `timedelta`. Above
   `_apply_worker_progress` add `_CLOCK_SKEW = timedelta(minutes=5)` and
   `_is_older_attempt(timeline, event)` with the rule above. In
   `upsert_from_event`, after the writer is recorded and before
   `prev = getattr(...)`, insert a late event before the first later timeline
   entry, log a warning, set
   `updated_at`, flush and return `(row.to_model(), False)`. Say so in the
   docstring. Add `tests/test_event_attempt_order.py` and the card test in
   `tests/test_card_intake.py`.
   → verify by `python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_event_attempt_order.py tests/test_card_intake.py tests/test_event_ingest_idempotency.py tests/test_store.py tests/test_store_concurrency.py`
   Deps: none
   Traps: the check must stay inside the locked `_writing()` block. A stored
   timeline entry is a JSON dict; read it through `CompletionEvent`.
   Skills: none
2. `apps/backend/cfactory/routes_events.py` (`ingest_event` docstring),
   `openapi.yaml` (`/api/events` description, which still names the old dedup
   key) and `docs/architecture.md` (WorkItem section): say that a late TFactory
   result is kept in the timeline only and answers `duplicate`.
   → verify by `PYTHONPATH=apps/backend python scripts/dump_api_contract.py --check`
   Deps: 1
   Traps: none. The repo keeps no changelog. `store.py` is not in the card
   lifecycle ledger, so the model is not rerun.
   Skills: none

## Tests

`python -m pytest -q -o "pythonpath=apps/backend tests"` passes. In a sandbox
without the `factory-cli` package metadata,
`tests/test_card_lifecycle_model.py::test_run_refuses_cfactory_from_outside_the_snapshot`
fails the same way on the base commit.

## Rollback

Revert the commit. No data to undo: late events are ordinary timeline entries.

## Deviations

None yet.

## Evidence

## Review triage

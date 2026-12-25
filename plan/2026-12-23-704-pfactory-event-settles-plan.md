---
status: approved
issue: 704
spec: spec/2026-12-23-704-pfactory-event-settles-plan.md
tiers:
  1: "heavy — security: an event must not settle another tenant's or card's stage"
  2: "light — two guide passages"
  3: "light — refresh the model ledger with the existing tool"
reviewers:
  - agy (plan)   # second provider checks the matching rule and the tenant scope
  - agy (diff)   # independent check of the card write and its guards
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/cards.py
  - tests/test_card_pfactory_event.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-23-704-pfactory-event-settles-plan.md
  - spec/2026-12-23-704-pfactory-event-settles-plan.md
  - plan/2026-12-23-704-pfactory-event-settles-plan.md
dependencies: []
---

# Plan: a PFactory event settles the plan stage of its own card (#704)

Decided by the manager on the owner's pre-approval of 2026-12-23.

A card's `plan` stage is settled only by the progress poll, at least 10 minutes
late. PFactory's event is missed because CFactory looks cards up by
`correlation_key` only (`_card_for_event`, `card_intake.py`).

Seen on PFactory `origin/dev`: `ingest_text` answers `session_id: 001-health`
with `correlation_key: null`. Its events carry no `id` and no `project_id`:

| status | `correlation_key` | `task_id` |
|---|---|---|
| rejected | `pf-001-health` | `001-health` |
| discarded | `pf-002-health` | `002-health` |
| emitted, with a repo | `o/r#7` | `003-health` |

CFactory sends PFactory no key, and `IngestTextBody` refuses unknown fields. No
PFactory change.

Approved design:

- The session (`task_id`) decides. When any card of the tenant, deleted ones
  included, holds it, the key lookup is never run.
- Only an event whose session no card holds takes the key lookup. That path can
  still find a card whose attempt sent another session, so `_stale` refuses it.
- AIFactory and TFactory events keep their behaviour. The one difference: they
  no longer settle a `plan` attempt from a foreign PFactory slice left on the
  work item.
- The rules of #696, #700 and #702 stay. `_settle` is not edited.
- No API, schema or PFactory change.

## Done when

| Outcome | Proven by (tests/test_card_pfactory_event.py) | When |
|---|---|---|
| O1 The current session's event settles the stage and a run continues | test_the_plans_own_event_settles_and_advances, test_an_ended_plan_without_a_build_blocks_the_card, test_a_discard_event_ends_a_stopping_plan, test_an_older_attempt_settles_on_the_id_it_holds, test_the_holder_on_the_events_key_keeps_its_status_write_back, test_the_session_picks_among_cards_on_one_key | pre-merge |
| O2 Other events settle no other plan stage | test_an_earlier_sessions_event_settles_nothing, test_other_events_settle_nothing, test_a_session_no_card_holds_settles_no_other_attempt, test_a_foreign_session_leaves_an_attempt_known_by_its_listed_id, test_an_attempt_with_no_session_id_is_not_judged_by_session, test_an_item_with_no_plan_slice_changes_nothing, test_a_late_event_leaves_a_stopped_plan, test_another_services_event_settles_nothing | pre-merge |
| O3 No other tenant and no second card | test_an_event_never_settles_another_tenants_card, test_the_events_route_never_settles_another_tenants_card, test_the_relay_socket_never_settles_another_tenants_card, test_a_held_session_never_reaches_the_key_lookup, test_a_held_sessions_progress_event_leaves_the_cards_alone, test_a_session_two_cards_claim_settles_neither, test_a_deleted_claimant_still_claims_the_session, test_a_deleted_card_on_the_events_key_is_not_written | pre-merge |
| O4 One result for event and poll | test_an_event_and_the_poll_give_one_result | pre-merge |

## Steps

1. Write `tests/test_card_pfactory_event.py`, see it fail, then fix.
   - red: `cd apps/backend && python -m pytest ../../tests/test_card_pfactory_event.py`
     fails before the fix (trial: 23 failed, 14 passed).
   - Test events have the shape in the table above, with no `id`. Import the
     fixtures of `tests/test_card_stage_actions.py`. The file holds the tests of
     the table above, 37 cases.
   - Test traps. A card reads a shared work item unfiltered only when its
     repository is known and its `ref` is the key: create one git connection and
     one repository, or the foreign-session tests pass for the wrong reason. The
     `client` fixture overrides `cards_store_dep` and `store_dep` without a
     tenant: the `/api/events` tenant test pops both and patches
     `api_deps.get_cards_store` and `api_deps.get_store`. The relay test calls
     `upstream_ws.handle_message`. The event-and-poll test sets `_POLL_GRACE` to
     0 and runs `card_ops.settle_polled` over a `PFactoryAdapter` listing.
   - `cards.py`, after `list_by_correlation_key` (near line 932): add
     `list_by_plan_session(session_id)`:
     `self._select(include_deleted=True).where(or_(plan["upstream_id"].as_string() == session_id,
     plan["listed_id"].as_string() == session_id, plan["ref"].as_string() == session_id))`
     with `plan = CardRow.stage_runs["plan"]`. `or_` is already imported.
   - `card_intake.py`, before `apply_status` (near line 2140): add
     `_plan_holders(cards, event, settings) -> list[Card]`. It returns `[]`
     unless `event.service is Service.PFACTORY`. If
     `(settings or get_settings()).multi_tenant`, set
     `cards = cards.scoped(cards.tenant)`. Return
     `cards.list_by_plan_session(event.task_id)`.
   - Same place: add `_settle_by_session(cards, card, key, event, *, settings,
     transport, on_dispatch) -> None`. Return for phase `worker` or
     `worker_progress`. `store = cards.scoped(card.tenant_id)`. Build
     `WorkItem(correlation_key=key)` with
     `pfactory=ServiceState(task_id=event.task_id, status=event.status)`.
     `_settle(store, card, view, applied, polled=True)`. Return if `plan` is not
     in `applied`. Then `_advance` and `_write_polled_status`.
   - In `apply_status`, replace the first line that sets `card`. With
     `holders = _plan_holders(...)`: if `event is None or not holders`, keep
     `_card_for_event`. Else `card = holders[0] if len(holders) == 1 else None`;
     if `card` is not None and its `correlation_key != item.correlation_key`,
     call `_settle_by_session` and set `card = None`. The existing
     `card is None or card.is_investigation` check then returns. No new
     `return` (ruff PLR0911). Do not add a `deleted_at` check: the store already
     refuses to write a deleted card.
   - `_stale`, after the `stage is not Stage.PLAN` check (near line 1870):
     `sent = entry.get("upstream_id") or entry.get("listed_id")`,
     `reported = getattr(item.pfactory, "task_id", None)`; if both are set,
     return `str(reported) != str(sent)`. Keep the history rule below it. Use
     `getattr`: a test in `test_card_stage_actions.py` passes a bare slice. Do
     not use `_session_id` here: it also reads `ref`, which can be a key.
   -> verify by the commands under Tests.
   Deps: none
   Traps: card keys repeat across tenants, so write through
   `cards.scoped(card.tenant_id)`. Touch nothing of the stop, mark and re-send
   code (#702).
   Skills: none
2. `docs/guides/planning-board.md`:
   - under "Stopping a plan" (near line 393), replace the bullet that says
     PFactory's events do not reach the `plan` stage;
   - before "When the completion event is lost", add "How a PFactory event finds
     its card": match on `task_id`, the holder decides, two holders and
     heartbeats, the foreign-session rule, the tenant rule.
   No OpenAPI change. The repo keeps no changelog.
   -> verify by reading it.
   Deps: 1
   Traps: none
   Skills: none
3. Commit steps 1 and 2, then run `factory verify run
   model-cfactory-card-lifecycle --note '#704: PFactory event matched by session'`
   and commit `verify/ledger.tsv` and `verify/history.tsv` (guide, "Running it").
   The ledger covers `card_intake.py` and `cards.py`, so the gate is stale until
   then. The model does not change: its `plan succeeds`, `plan fails`,
   `plan is stuck` and `dispatch` transitions are what the event now delivers.
   -> verify by `tests/test_card_lifecycle_model.py`.
   Deps: 1, 2
   Traps: never edit the ledger by hand; history is append-only.
   Skills: none

## Post-merge

None.

## Tests

From `apps/backend`, with the test venv, a temporary `HOME`, no xdist:

- `python -m pytest ../../tests/test_card_pfactory_event.py`: 37 passed.
- `ruff check` and `ruff format --check` on the changed files pass.
  `mypy --strict` on `card_intake.py` and `cards.py` reports no more errors than
  on the base (37 each in the trial).
- The whole suite in 4 parts (`ls ../../tests/test_*.py | awk "NR%4==N"`).
  Trial: 2611 passed, 1 skipped, 5 failed. Three failures are the `test_gate_*`
  tests of `test_card_lifecycle_model.py` ("stale" until step 3).
  `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on the
  unchanged base with this venv.
  `test_the_prompts_this_service_actually_ships_would_trigger_a_deploy` needs a
  git checkout, which the trial copy was not.

## Limits

The risks in the spec stand. In short: a foreign session can still change a
card's status through the existing write-back when none of its stages is in
flight; the key lookup on the unbound relay socket still searches every tenant
and needs its own issue; a holder whose event cannot be attributed on a shared
key waits for the poll.

## Rollback

Revert the commits. No data or schema change.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_card_pfactory_event.py` with the code of dev → 23 failed, 14 passed
- 1: 71397dd
- 1: `pytest` over the whole of tests/ in four parts, before step 3 → 2612 passed, 1 skipped, 4 failed (three stale gates that step 3 clears; test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev on this machine too)
- 2: docs/guides/planning-board.md
- 3: 0fba6ab
- 3: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_pfactory_event.py` → 37 passed
- O2: `pytest tests/test_card_pfactory_event.py` → 37 passed
- O3: `pytest tests/test_card_pfactory_event.py` → 37 passed
- O4: `pytest tests/test_card_pfactory_event.py` → 37 passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] an event of a held session can settle another card through the key => fixed (f890c50)
- agy-plan r1 F2 the guide would contradict itself => fixed (f890c50)
- agy-plan r1 F3 the outcome table has a row twice => fixed (f890c50)
- agy-plan r1 F4 no case for a late event on a stopped plan => fixed (f890c50)
- agy-plan r1 F5 the settings are not resolved before the tenant check => fixed (f890c50)
- agy-plan r2: 0 findings
- agy-diff r1: 0 findings

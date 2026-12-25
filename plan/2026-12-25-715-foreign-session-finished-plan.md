---
status: approved
issue: 715
tiers:
  1: "standard — a narrower status write-back rule, with a regression check"
  2: "light — one guide passage"
  3: "light — refresh the model ledger with the existing tool"
reviewers:
  - agy (plan)   # second provider checks which sessions and stage states the rule covers
  - agy (diff)   # independent check of the status write-back
files:
  - apps/backend/cfactory/card_intake.py
  - tests/test_card_pfactory_foreign_session.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - plan/2026-12-25-715-foreign-session-finished-plan.md
dependencies: []
---

# Plan: an unknown PFactory session does not move a card with a finished plan (#715)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

A card's `plan` stage is `done`. Another PFactory session on the same key
reports `failed`. The card turns `blocked`, while the stage record still says
`done`. The reverse also happens: a `failed` plan is shown `in_progress`.

Cause, in `apps/backend/cfactory/card_intake.py`:

- No card holds the foreign session, so `_card_for_event` picks the card by key.
- `status_for`, inside `apply_status` (near line 2274), ignores a slice that
  `_stale` rejects only when the stage is `dispatched`. A `done` or `failed`
  plan reads the foreign slice.
- `_advance`, which runs before `status_for`, writes `blocked` on every event
  while a stage is `failed`. So a foreign event also undoes a hand move.

## Proposed outcome

- **O1.** A session that is not the attempt's own does not change the status of
  a card whose `plan` stage is `done` or `failed`, neither by its own report
  nor through `_advance`. The live work item still updates. An event with an empty session id counts as not its own. An attempt
  that recorded no session id rejects only empty ids and the card's earlier
  sessions.
- **O2.** The plan's own session, and a card with no `plan` record, behave as
  before.

## Design

One rule, `_foreign_to_finished(item, entry)`: the `plan` stage is `done` or
`failed`, and the slice's session id is empty or `_stale` rejects it. It is
used in two places in `apply_status`.

- After `_settle`, for a PFactory event: if the event's session is foreign and
  `_settle` changed no stage record, return. Neither `_advance` nor the status
  write runs. The check reads the event's session id, not the slice's, because
  a heartbeat leaves the slice's id standing.
- In `status_for`: a foreign `pfactory` slice of the card's view gets
  `status=None`. It then has no say in the card status. This covers later
  events (the card's own heartbeat, a `code` or `test` event) that still find
  the foreign session in the work item. A `dispatched` stage keeps the
  `running` replacement of #700.

`_stale` is not changed. It rejects a session other than the one the attempt
sent, and, for an attempt with no session id, a session from its history. It
lets an empty id through when there is no history, so the new rule rejects an
empty id on a finished plan itself.

In `status_for` the rule reads the work item's slice, not the event. So a later
heartbeat of the card's own session does not pick the foreign status up.

The slice gets no status rather than the record's (`_RECORD_SLICE`). The record
status would repair a card already moved by this bug, but it would also undo a
hand move on every foreign event (tried in the trial).

It covers an earlier session of a re-planned card too. Today a late `failed`
from a discarded session blocks the card in the same way.

What already protects the other paths:

| Path | Protection |
|---|---|
| `plan` in flight | `_stale` (#700, #704) |
| `plan` stopping or stopped | `mutate` writes no status (#584) |
| Poll (`settle_polled`) | touches in-flight stages only; the status comes from the records (`_polled_status`), not the work item |
| Held session on another key (`_settle_by_session`) | current session only; status from the records |
| Plan never sent (refused) | `_holds_refused` keeps the card `blocked` for an empty id. An unknown session can still unblock it: #689 reads that report as a send whose answer was lost (see Out of scope) |
| Plan sent from outside CFactory | no `plan` record, so the rule does not apply |

Not changed (see Out of scope): `code` and `test` events.

No API, schema, setting or dependency change.

## Done when

| Outcome | Proven by (tests/test_card_pfactory_foreign_session.py) | When |
|---|---|---|
| O1 A foreign session leaves a finished plan's card alone | test_an_unknown_session_leaves_a_done_plan, test_an_unknown_session_does_not_unblock_a_failed_plan, test_a_heartbeat_after_a_foreign_event_keeps_the_status, test_a_hand_move_survives_an_unknown_session, test_an_unknown_session_leaves_a_done_plan_while_code_waits, test_an_earlier_sessions_late_event_leaves_a_done_plan, test_an_event_with_no_session_id_leaves_a_done_plan, test_an_attempt_with_no_session_id_ignores_an_earlier_session (also an empty id) | pre-merge |
| O1 A foreign event that settles another stage still advances the card | test_an_unknown_session_still_settles_and_advances_the_rest | pre-merge |
| O2 Own session and outside plans as before | test_the_plans_own_later_event_still_shows, test_a_plan_started_outside_cfactory_still_mirrors | pre-merge |

## Steps

1. Add `tests/test_card_pfactory_foreign_session.py` (16 cases), see it fail,
   then fix `card_intake.py`. Add above `_settle`:

   ```python
   def _foreign_to_finished(item: WorkItem, entry: dict[str, Any]) -> bool:
       """Whether the PFactory slice is not from the session of a finished plan (#715)."""
       if entry.get("status") not in (DONE, FAILED):
           return False
       # An empty id names no session.
       return not item.pfactory.task_id or _stale(item, Stage.PLAN, entry)
   ```

   In `apply_status`, between the re-keyed check and `_advance`:

   ```python
   if event is not None and event.service is Service.PFACTORY:
       # #715: a foreign session on a finished plan that settled nothing moves nothing,
       # not even through ``_advance``. The event names the session: a heartbeat
       # leaves the slice's id standing.
       sent_by = item.pfactory.model_copy(update={"task_id": event.task_id})
       view = item.model_copy(update={"pfactory": sent_by})
       plan = _entry(_runs(settled), Stage.PLAN.value)
       if _foreign_to_finished(view, plan) and _runs(settled) == _runs(card):
           return None
   ```

   Replace the first `if` in `status_for`'s loop:

   ```python
   entry = _entry(runs, stage.value)
   # #715: a finished plan is not moved by a session it never sent either.
   ended = stage is Stage.PLAN and _foreign_to_finished(item, entry)
   if ended or (entry.get("status") == DISPATCHED and _stale(item, stage, entry)):
       # #700: an earlier run's result must not block or finish the card.
       name = STAGE_SERVICE[stage].value
       status = None if ended else "running"
       slice_ = getattr(seen, name).model_copy(update={"status": status})
       seen = seen.model_copy(update={name: slice_})
   ```

   - red: `cd apps/backend && python -m pytest ../../tests/test_card_pfactory_foreign_session.py`
     (trial: 13 failed, 3 passed before the fix; 16 passed after. The three that
     pass before are the two O2 tests and the settle test, which guards the
     "settled nothing" clause: it fails when that clause is removed.)
   - Test traps. PFactory's answer and events use the key `owner/repo#7`. With a
     `pf-<session>` key each session has its own work item and the earlier
     session case passes for the wrong reason. A card with no stage record at
     all mirrors nothing (`card_scope.scoped_item` gives it an empty view), so
     the outside-plan test gives it a `code` record with `ref` equal to the key.
   -> verify by the commands under Tests.
   Deps: none
   Traps: other open work changes `card_intake.py` (#713, #716, #717). Keep the
   edit to these lines.
   Skills: none
2. `docs/guides/planning-board.md`, "How a PFactory event finds its card": after
   the last bullet add that once a `plan` stage is `done` or `failed`, a session
   other than that attempt's (or an empty id) still updates the live work item but no longer
   changes the card's status, and that a card with no `plan` record follows its
   key as before. Say also that an attempt with no session id ignores only
   empty ids and the earlier sessions, and that a card already moved is corrected by hand. The
   repo has no changelog and no OpenAPI field changes.
   -> verify by reading the section.
   Deps: 1
3. The manager runs the model check (`python3 -I scripts/model_check_cfactory_card.py`
   through the ledger tool) because `card_intake.py` is covered by
   `model-cfactory-card-lifecycle`, and commits `verify/ledger.tsv` and
   `verify/history.tsv`.
   -> verify by `tests/test_card_lifecycle_model.py`.
   Deps: 1

## Tests

From `apps/backend`: `python -m pytest ../../tests/test_card_pfactory_foreign_session.py ../../tests/test_card_pfactory_event.py ../../tests/test_card_stage_actions.py ../../tests/test_card_lifecycle_model.py`,
then `ruff check` and `ruff format --check` on the changed Python files.

Trial: the 80 test files that mention cards, completion events or the ledger,
the new one included, gave 2154 passed, 4 failed. Three failures say the model
ledger is stale, which step 3 clears.
`test_run_refuses_cfactory_from_outside_the_snapshot` also fails on `dev`.
`ruff check` and `ruff format --check` pass.

## Out of scope

- An attempt that recorded neither `upstream_id` nor `listed_id` (an older
  record, or a PFactory answer without a session id) still follows an unknown
  session. Its own session cannot be told from a foreign one.
  This includes a refused send: an unknown session still unblocks the card when
  `_reported_unsent` takes its report for a lost answer (#689). Tried: an empty
  id leaves such a card `blocked`, an unknown id moves it to `in_progress`.
- Cards already moved by a foreign session are not repaired. Move them by hand.
  No migration.
- No test pins `code` and `test` stages as unchanged: it would assert the gap
  below as wanted behaviour.
- A `failed` event of an unknown AIFactory or TFactory task still blocks a card
  whose `code` or `test` stage is `done`. Seen for `code` in the trial. A newer
  build of the same issue may be wanted on the card, so it needs its own issue.

## Rollback

Revert the commit. No data or schema change.

## Deviations

## Evidence

- 1 red: `pytest tests/test_card_pfactory_foreign_session.py` on dev → 13 failed, 3 passed
- 1: `pytest tests/test_card_pfactory_foreign_session.py` → 16 passed
- 1: `pytest tests` in four parts, before step 3 → 2732 passed, 1 skipped, 4 failed; three are the stale model evidence that step 3 refreshes, the fourth (test_run_refuses_cfactory_from_outside_the_snapshot) fails on dev here too
- 2: docs/guides/planning-board.md
- 3: `factory verify run model-cfactory-card-lifecycle` → holds
- 3: `pytest tests/test_card_lifecycle_model.py` → 42 passed, 1 failed (the known local failure)
- O1: `pytest tests/test_card_pfactory_foreign_session.py` → 16 passed
- O2: `pytest tests/test_card_pfactory_foreign_session.py` → 16 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] foreign session moves a hand-moved failed-plan card via _advance => fixed (apps/backend/cfactory/card_intake.py)
- agy-plan r1 F2 design table overstates _holds_refused for a refused plan => fixed (plan/2026-12-25-715-foreign-session-finished-plan.md)
- agy-plan r1 F3 ingested case passes without the fix; no empty-id case for an attempt with no session id => fixed (tests/test_card_pfactory_foreign_session.py)
- agy-diff r1: 0 findings

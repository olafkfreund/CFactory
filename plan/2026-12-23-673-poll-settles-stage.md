---
status: draft
issue: 673
spec: spec/2026-12-23-673-poll-settles-stage.md
tiers:
  1: "heavy - concurrency: decides what counts as finished, and so whether paid work is sent"
  2: "heavy - concurrency: a locked claim on the path that sends paid work upstream"
  3: "heavy - concurrency: settles and dispatches from a second source that races events and stops"
  4: "heavy - concurrency and deployment: the poll loop starts dispatching"
  5: "light - one guide paragraph"
  6: "light - records the card model evidence, with an existing CI check"
reviewers:
  - agy (plan) # second provider on a heavy concurrency change
  - agy (diff) # independent check of the race handling
files:
  - apps/backend/cfactory/adapters/base.py
  - apps/backend/cfactory/adapters/aifactory.py
  - apps/backend/cfactory/adapters/pfactory.py
  - apps/backend/cfactory/adapters/tfactory.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/progress.py
  - docs/guides/planning-board.md
  - tests/test_card_poll_settle.py
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-23-673-poll-settles-stage.md
  - spec/2026-12-23-673-poll-settles-stage.md
  - plan/2026-12-23-673-poll-settles-stage.md
dependencies: []
---

# Plan: a polled result finishes the card's stage (CFactory#673)

Today a lost completion event leaves a stage `dispatched` for good: the poll
loop updates the work item only. After this change it also settles the card's
in-flight stage, through the same code as an event.

Base branch `dev`. #675 and #672 are merged. Line numbers are from `6000ba3`.
A trial of steps 1 to 5 was built on that commit.

Decisions (by the manager under the owner's delegation of 2026-12-23):

- Polling acts only on cards with a `dispatched` or `stopping` stage, and
  settles only on a fresh, final result. A polled `stuck` is left to the event.
- Polling may dispatch the next stage of a run.
- An entry dispatched before this change (no `listed_id` key) is settled and
  nothing is dispatched after it.
- No new table or setting. No route or OpenAPI change.
- Only the poll loop settles. `POST /api/refresh` needs only a read key.
- #675's `ended` key on stage entries stays.
- A result is acted on after it has been listed for 10 minutes
  (`_POLL_GRACE`), so the event comes first.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- A TFactory result settles a stage only when the entry's `upstream_project`
  equals the row's project. If either is missing, the poll does not settle it.
  Ambiguity is counted over every card with a dispatch record, in every tenant.
- Every write by the poll checks again, under the row lock, that the stage is in
  flight with the same run id. No write when nothing changed.
- The poll sets a card status from all stage records, under the same lock.
- The claim before a dispatch uses the send window `stop_stage` uses.

Design decisions:

- `apply_polled` reads the listed adapter items, never the stored work item,
  and builds a `WorkItem` with only the matched stage. So it must not use
  `card_status_for` for the card status: that cannot see the other stages. Do not
  call `apply_status`: `card_scope.scoped_item` rebuilds the item from events and
  would drop a polled result.
- Final results: PFactory `status` `emitted` (as `completed`), `failed`,
  `rejected`; not `approved`. AIFactory a terminal status, or `human_review`
  with reason `completed` (as `completed`) or `errors` (as `failed`). TFactory
  a terminal status. `stuck` and `stalled` never.
- Fresh: AIFactory and TFactory need row `updated_at` later than
  `dispatched_at` (naive read as UTC). PFactory needs no time: each ingest is a
  new session.
- No match when two rows have the id, or two stage records claim it (every
  record counts, in flight or not). TFactory also needs the same project.

Not covered: a person's `run` or stage action does not look at the claim, as
today. A claim too old to send leaves the stage `queued`; after a polled result
only a person's `run` sends it then.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a polled final result finishes the stage and a run goes on | `test_a_polled_result_finishes_the_stage`, `test_the_poll_loop_settles`, `test_aifactory_lists_a_finished_build_for_review`, `test_aifactory_errors_for_review_is_a_failure`, `test_a_result_settles_only_after_it_has_stood`, `test_the_listed_id_is_matched_when_the_key_is_an_issue`, `test_an_old_entry_matches_on_its_ref_without_the_prefix` | pre-merge |
| O2 it happens once | `test_a_polled_result_dispatches_the_next_stage_once`, `test_two_advances_from_one_read_send_one_stage`, `test_an_event_that_lands_during_a_poll_wins`, `test_a_lapsed_claim_is_sent_again`, `test_a_stalled_claim_sends_nothing`, `test_a_stage_that_moved_on_is_not_claimed`, `test_a_live_claim_is_not_sent_again`, `test_an_unsettled_stage_sends_nothing_after_it`, `test_a_polled_dispatch_is_audited` | pre-merge |
| O5 the status is the one an event would leave | `test_the_other_stages_decide_the_card_status`, `test_a_polled_plan_alone_is_not_done`, `test_a_stopped_stage_keeps_the_card_status`, `test_a_failed_stage_redispatched_during_a_poll_stays_running` | pre-merge |
| O3 an earlier run does not finish a newer attempt | `test_a_result_from_an_earlier_run_is_ignored`, `test_a_result_that_is_not_final_changes_nothing`, `test_an_approved_plan_is_not_yet_a_result`, `test_a_changed_listing_starts_the_wait_again`, `test_a_time_without_a_zone_is_utc` | pre-merge |
| O4 an old stranded card is finished without a dispatch | `test_an_attempt_from_before_the_deploy_settles_without_dispatching` | pre-merge |
| O5 wrong card, wrong tenant, wrong project or a read key never settles | `test_refresh_does_not_settle`, `test_an_id_two_attempts_claim_settles_neither`, `test_a_tfactory_key_two_tenants_share_settles_neither`, `test_another_tenants_card_is_settled_in_its_own_tenant`, `test_a_stopping_stage_ends_stopped`, `test_a_tfactory_result_of_another_project_is_ignored`, `test_a_tfactory_attempt_with_no_project_is_not_settled`, `test_an_id_two_rows_list_settles_nothing` | pre-merge |
| O2 a poll writes only for the attempt it read | `test_no_sighting_is_kept_for_an_attempt_that_moved_on`, `test_a_newer_attempt_that_appears_during_a_poll_is_left_alone`, `test_an_unchanged_sighting_is_not_written_again`, `test_a_sighting_already_cleared_is_not_written_again`, `test_nothing_is_locked_when_there_is_nothing_to_clear` | pre-merge |
| O1 one failure does not stop the poll | `test_one_broken_card_does_not_stop_the_others`, `test_a_failing_settle_does_not_stop_the_poll` | pre-merge |

## Steps

1. Adapters report the final result. In `adapters/base.py` `AdapterItem`
   (after `created_at`, line 34) add `result: str | None = None` and
   `result_at: str | None = None`.
   - `adapters/tfactory.py` `_normalize` (128): `result` is the row status when
     `is_terminal(status)`; `result_at = first(row, "updated_at")`.
   - `adapters/aifactory.py` `_normalize` (39): the same, with
     `first(row, "updated_at", "updatedAt")`; when status is `human_review`,
     `result = {"completed": "completed", "errors": "failed"}.get(str(reason))`.
   - `adapters/pfactory.py` `_normalize` (27): from the raw `status` field, not
     `board_state`:
     `{"emitted": "completed", "failed": "failed", "rejected": "rejected"}`.
   - `to_state` does not carry the new fields.
   → verify by `pytest -q -o pythonpath=apps/backend tests -k adapter`
   Deps: none
   Traps: import `is_terminal` as `from cfactory.status_taxonomy import ...`
   (ruff TID252).
   Skills: none

2. Claim a queued stage before sending it. Add `tests/test_card_poll_settle.py`
   first (all tests named above; it imports the fixtures of
   `tests/test_card_stage_actions.py`, but defines its own `upstream` fixture
   whose answer names `workspace_project_id`) and see it fail.
   - red: `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py -k "claim or two_advances"`
   - In `card_intake.py`, new `_claim(store, card, stage) -> Card | None` next
     to `_advance` (1346). One `update_stage_runs` mutate: return None unless
     the entry is `queued` with the same `run_id` as on `card`, and
     `_relay_due({"stop_relay_at": entry.get("claimed_at")}, now)`. Else set
     `claimed_at` and `revision + 1`. Return the written card only if this call
     claimed (track with a `nonlocal` flag).
   - `_advance` (1346): claim first; on None return
     `store.get(card.card_key) or card`; else `dispatch_stage` with the claimed
     card. It must be the claimed card: `_write_runs` drops a write whose
     `(run_id, revision)` is not the one it saw.
   - Next to `_stop_in_flight` (537) add `_send_window_over(stamp)`:
     `_relay_due` on `stamp` with `now` moved forward by
     `_STOP_RELAY_GRACE_S - _STOP_RELAY_SEND_WINDOW_S`. `stop_stage` (1207)
     calls it instead of its inline test.
   - `_advance` passes the entry's `claimed_at` to `dispatch_stage` (908), which
     passes it to `_send` (711). Just before `execute_action`, `_send` returns
     not dispatched, writing nothing, when `claimed_at` is set and
     `_send_window_over(claimed_at)`. Explicit actions pass none.
   → verify by `test_two_advances_from_one_read_send_one_stage` and
   `pytest -q -o pythonpath=apps/backend tests/test_card_stage_actions.py tests/test_dispatch_receipt.py`
   Deps: none
   Traps: `mutate` must not call the store. Run pytest with a temporary `HOME`.
   Skills: none

3. Settle from a listing.
   - red: `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py`
   - `cards.py`, before `def list` (946): `stage_run_cards()` returns
     `(row.tenant_id, self._card(row))` for every row of
     `view._select().where(CardRow.stage_runs.cast(String) != "{}")`, with
     `view = copy.copy(self); view._tenant = None`.
   - `card_intake.py` `_send` (799): add `"listed_id": _listed_id(body)` to the
     dispatched entry, always, even when None. `_listed_id` returns
     `task_id or session_id or spec_id` of a dict body, as str.
   - `card_intake.py`, before `_settle` (1302): `_polled_status(runs)` returns
     the card fields from all stage records. Any `stopping` or `stopped`: none.
     Else any `dispatched`: `in_progress`. Else any `failed`: `blocked`. Else
     `done` when code or test is `done` and nothing is `queued`, else
     `in_progress`.
   - `card_intake.py` `_settle`: add `polled: bool = False`. When True,
     `mutate` adds `_polled_status(runs)` to the card fields, so the status is
     written with the verdict. `apply_status` is not changed.
   - `card_intake.py` `_settle`: also add `applied: list[str] | None = None`,
     cleared at the start of `mutate` and filled with each stage it settles
     (as `_write_runs` does with `applied_names`).
   - `card_intake.py`: `_POLL_GRACE = timedelta(minutes=10)` and
     `_held(store, card, stage, entry, result) -> bool`. One
     `update_stage_runs` mutate keeps `entry["polled"] = {run_id, result,
     since}`; a different result or none replaces it (None clears it). The
     mutate writes nothing unless the entry is still `dispatched` or `stopping`
     with the same `run_id`; nothing for the same result again; nothing when
     there is no result and no sighting. The revision is not changed. True when
     `now - since >= _POLL_GRACE`. Return early, without the lock, when there is
     neither a result nor a `polled` value.
   - `card_intake.py`, at the end: `_listed_ids(card, stage, entry)` (the
     entry's `listed_id`, `upstream_id`, `ref`, `ref` without `af-`/`pf-`, and
     `card.card_key` for TFactory); `_fresh(entry, item)`;
     `_in_flight(rows)`; and `apply_polled(cards, items, *, settings,
     transport, on_dispatch)`:
     index all items by `(service, task_id)`, those
     not finished too; return early when there are none; count the ids of every
     stage record of every row, whatever its status; for each in-flight entry
     take the items of its service whose `task_id` is in its ids; skip unless
     there is exactly one and only one record claims that id; for TFactory skip
     unless the entry has an `upstream_project` equal to the item's
     `project_id`; use `cards.scoped(tenant)` when
     `settings.multi_tenant`, else `cards`; build
     `WorkItem(correlation_key=card.correlation_key or card.card_key).model_copy(update={service.value: ServiceState(task_id=..., status=item.result)})`;
     `result = item.result if _fresh(...) else None`; skip unless `_held(...)`;
     call `_settle(..., applied, polled=True)`; skip unless this stage is in
     `applied`; call `_advance` only if `"listed_id" in entry` and no stage of
     the settled card is `failed`. Catch and log per card, with `sanitize_log`.
   → verify by `tests/test_card_poll_settle.py` (the polling tests pass after
   step 4)
   Deps: 1, 2
   Traps: `dispatch_stage` needs `# noqa: PLR0913`. Ruff limits branches to 12, hence `_in_flight`. mypy strict:
   do not pass `**{service: state}` to `WorkItem`. Card keys are unique only
   per tenant, so never update by key through an unscoped store when
   multi-tenant is on.
   Skills: none

4. Call it from the poll loop only.
   - red: `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py -k "poll_loop or refresh"`
   - `card_ops.py`, before `_github` (220):
     `settle_polled(cards, audit, items, *, endpoint, transport=None)` calls
     `card_intake.apply_polled` with
     `dispatch_recorder(AuditContext(audit, SEQUENCE_ACTOR, endpoint=endpoint))`,
     inside `try/except Exception` that logs a warning.
   - `progress.py`: `poll_progress_once` (122) takes
     `on_items: Callable[[list[AdapterItem]], None] | None = None` and calls it
     with each adapter's `items` after hydrate, reconcile and prune, when
     `store` is set. `_poll_loop` passes
     `partial(card_ops.settle_polled, get_cards_store(), get_audit_store(), endpoint="progress-poll")`.
     Import `card_ops` inside `_poll_loop`: at module level it is a cycle
     (`card_ops` → `access` → `api_deps` → `progress`).
   - Leave `routes_events.py` alone: refresh needs only a read key.
   → verify by `pytest -q -o pythonpath=apps/backend tests`
   Deps: 3
   Traps: `poll_progress_once` is at ruff's branch limit; do not add a branch
   beyond the `on_items` check.
   Skills: none

5. `docs/guides/planning-board.md`, end of "Status write-back" (before the next
   `---`): a short subsection "When the completion event is lost" (only the poll
   loop, not refresh; only finished or failed results; after 10 minutes; only
   the current attempt; TFactory only for the project it was sent to; a card dispatched earlier is finished and needs `run`
   again).
   → verify by reading the diff
   Deps: 4
   Traps: none
   Skills: none

6. Refresh the card model evidence. `card_intake.py` and `cards.py` are
   covered by `model-cfactory-card-lifecycle`, so it is now stale and three
   gate tests in `tests/test_card_lifecycle_model.py` fail. After the code is
   committed (and after any later rebase), run
   `factory verify run model-cfactory-card-lifecycle --note 'polled results
   settle stages and _advance claims the queued stage (CFactory#673); no
   lifecycle rule changed'`, then commit `verify/ledger.tsv` and
   `verify/history.tsv`. Setup is in `docs/guides/planning-board.md`,
   "Updating the evidence". If the model does not hold, stop and return to the
   spec.
   → verify by `pytest -q -o pythonpath=apps/backend tests/test_card_lifecycle_model.py`
   Deps: 1, 2, 3, 4
   Traps: `history.tsv` is append-only. Uncommitted covered files are refused.
   Skills: none

## Post-merge

1. After the deploy, check that no card shows a dispatch in the audit log that
   nobody expected, from actor `SEQUENCE_ACTOR` with endpoint `progress-poll`.

## Tests

From the repository root, with a temporary `HOME`:

```bash
pytest -q -o pythonpath=apps/backend tests/test_card_poll_settle.py
pytest -q -o pythonpath=apps/backend tests
```

Expected: the new file passes (50 tests); on the old code 48 fail, most of them
only because the new functions do not exist; the whole suite has no failure that
`dev` does not have. `test_run_refuses_cfactory_from_outside_the_snapshot` fails
on plain `dev` too. Card model tests say `stale` until step 6.

## Rollback

Revert the PR. The extra `stage_runs` keys (`listed_id`, `claimed_at`,
`polled`) are ignored by the old code. Stages already settled and stages already dispatched
stay as they are.

## Deviations

None yet.

## Evidence

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 the TFactory project is not checked and ambiguity counts only stages in flight => fixed (step 3)
- agy-plan r1 F2 a kept sighting is written without checking the attempt under the lock => fixed (step 3)
- agy-plan r1 F3 the status write can turn a blocked card into done => fixed (step 3)
- agy-plan r1 F4 the claim has no send window => fixed (step 2)
- agy-plan r1 F5 old line numbers and outcome rows without an id => fixed (updated)

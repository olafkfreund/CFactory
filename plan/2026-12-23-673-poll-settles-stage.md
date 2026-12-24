---
status: approved
issue: 673
spec: spec/2026-12-23-673-poll-settles-stage.md
tiers:
  1: "heavy - concurrency: decides what counts as finished, and so whether paid work is sent"
  2: "heavy - concurrency: a locked claim on every path that sends paid work upstream"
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
  - tests/test_dispatch_receipt.py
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

Base branch `dev`. #675 and #672 are merged. Line numbers are from `85cc778`.
A trial of steps 1 to 5 was built on that commit.

#661 merges first. It also edits `progress.py` (`_poll_loop`) and
`upstream_ws.py`. This plan does not touch `upstream_ws.py`. The trial patch
applies on #661 with reduced context (`git apply -C1`), and the poll, stage
action, progress and tenant live tests pass there.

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
- Every write by the poll checks again, under the row lock, that the stage is in
  flight with the same run id. No write when nothing changed.
- The claim before a dispatch uses the send window `stop_stage` uses.
- An advance claims only if, in the same locked write, no stage is dispatched,
  failed, stopping or stopped, and no earlier stage is queued.
- While a claim is active, a stop and a person's run or stage action for that
  stage are refused. After the window they work as before.
- A polled result leaves the card status an event would leave, for every
  combination of stage states. Both use `card_status_for`. A table test proves
  it.
- Ambiguity is counted over every card with a dispatch record, in every tenant,
  soft-deleted cards too.
- The poll always writes through the card's tenant-scoped store.

Design decisions:

- `apply_polled` reads the listed adapter items, never the stored work item,
  and builds a `WorkItem` with only the matched stage. So `_settle` cannot
  settle another stage from an old slice. Do not call `apply_status`:
  `card_scope.scoped_item` rebuilds the item from events and would drop a
  polled result.
- Final results: PFactory `status` `emitted` (as `completed`), `failed`,
  `rejected`; not `approved`. AIFactory a terminal status, or `human_review`
  with reason `completed` (as `completed`) or `errors` (as `failed`). TFactory
  a terminal status. `stuck` and `stalled` never.
- Fresh: AIFactory and TFactory need row `updated_at` later than
  `dispatched_at` (naive read as UTC). PFactory needs no time: each ingest is a
  new session.
- No match when two rows have the id, or two stage records claim it (every
  record counts, in flight or not). TFactory also needs the same project.
- The claim is `claimed_at` on the queued entry. It is taken by every send, in
  `_send`, just before the request. It does not change the revision, so
  revisions stay as they are today. It is active for `_STOP_RELAY_GRACE_S`
  (15 s).
- A claim left by a dead process lapses. Then `run`, the stage action, `stop`
  and a later event all work on the queued stage.
- One send per queued attempt: a second caller that read the same queued entry
  now sends nothing. `test_same_queued_attempt_only_returns_a_receipt_to_the_writer`
  expected two upstream calls and now expects one.
- Card status for the poll: each record becomes a work item slice
  (`dispatched` as `running`, `done` as `completed`, `failed` as `failed`).
  A dispatch the upstream refused (`failed` with no `dispatched_at`) has no
  task, so no slice. `queued` and no record give none. Then
  `card_status_for(item, remaining=any stage queued or dispatched)`. Any
  `stopping` or `stopped`: the status is left alone.

Known and kept: when a build finishes and the test dispatch is refused, an
event leaves the card `done`. The poll now does the same. Changing that rule is
not part of this issue.

Not covered: two people's actions on a stage that was not queued can still both
send, as today. A claim too old to send leaves the stage `queued`; after a
polled result only a person's `run` sends it then.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a polled final result finishes the stage and a run goes on | `test_a_polled_result_finishes_the_stage`, `test_the_poll_loop_settles`, `test_aifactory_lists_a_finished_build_for_review`, `test_aifactory_errors_for_review_is_a_failure`, `test_a_result_settles_only_after_it_has_stood`, `test_the_listed_id_is_matched_when_the_key_is_an_issue`, `test_an_old_entry_matches_on_its_ref_without_the_prefix`, `test_a_stopping_stage_ends_stopped`, `test_one_broken_card_does_not_stop_the_others`, `test_a_failing_settle_does_not_stop_the_poll` | pre-merge |
| O2 a stage is sent and written once | `test_a_polled_result_dispatches_the_next_stage_once`, `test_two_advances_from_one_read_send_one_stage`, `test_a_claim_checks_the_whole_sequence`, `test_a_live_claim_is_not_sent_again`, `test_a_stop_is_refused_while_the_send_is_claimed`, `test_a_person_is_refused_while_the_send_is_claimed`, `test_a_person_can_run_a_stage_whose_claimer_died`, `test_a_stale_run_does_not_requeue_a_claimed_stage`, `test_a_refused_claim_is_not_audited`, `test_a_lapsed_claim_is_sent_again`, `test_a_stalled_claim_sends_nothing`, `test_a_stage_that_moved_on_is_not_claimed`, `test_an_event_that_lands_during_a_poll_wins`, `test_no_sighting_is_kept_for_an_attempt_that_moved_on`, `test_an_unchanged_sighting_is_not_written_again`, `test_a_polled_dispatch_is_audited` | pre-merge |
| O3 an earlier run does not finish a newer attempt | `test_a_result_from_an_earlier_run_is_ignored`, `test_a_result_that_is_not_final_changes_nothing`, `test_an_approved_plan_is_not_yet_a_result`, `test_a_changed_listing_starts_the_wait_again`, `test_a_time_without_a_zone_is_utc`, `test_a_newer_attempt_that_appears_during_a_poll_is_left_alone` | pre-merge |
| O4 an old stranded card is finished without a dispatch | `test_an_attempt_from_before_the_deploy_settles_without_dispatching` | pre-merge |
| O5 never the wrong card, and the status an event would leave | `test_a_polled_status_is_the_one_an_event_leaves`, `test_the_status_is_written_with_the_verdict`, `test_an_id_two_attempts_claim_settles_neither`, `test_an_id_two_rows_list_settles_nothing`, `test_a_tfactory_key_two_tenants_share_settles_neither`, `test_a_tfactory_result_of_another_project_is_ignored`, `test_a_tfactory_attempt_with_no_project_is_not_settled`, `test_a_deleted_card_still_claims_its_ids`, `test_a_deleted_card_is_not_settled`, `test_another_tenants_card_is_settled_in_its_own_tenant`, `test_refresh_does_not_settle` | pre-merge |

## Steps

1. Adapters report the final result. In `adapters/base.py` `AdapterItem`
   (after `created_at`, line 34) add `result: str | None = None` and
   `result_at: str | None = None`.
   - red: `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py -k "aifactory_ or approved_plan"`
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

2. One claim for every send. Add `tests/test_card_poll_settle.py` first (it
   imports the fixtures of `tests/test_card_stage_actions.py`, but defines its
   own `upstream` fixture whose answer names `workspace_project_id`) and see it
   fail. In `tests/test_dispatch_receipt.py` change the last assert of
   `test_same_queued_attempt_only_returns_a_receipt_to_the_writer` to one
   upstream call.
   - red: `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py tests/test_dispatch_receipt.py -k "claim or stale_run or two_advances or same_queued"`
   - All in `card_intake.py`. Next to `_stop_in_flight` (537) add:
     `_sending(entry)`: status `queued` and not
     `_relay_due({"stop_relay_at": entry.get("claimed_at")}, now)`.
     `_being_sent(card, stage)`: `StageRefusal("stage_already_running", ...)`
     whose text says to wait 15 s, read the card again and try again.
     `_send_window_over(stamp)`: `_relay_due` with `now` moved forward by
     `_STOP_RELAY_GRACE_S - _STOP_RELAY_SEND_WINDOW_S`; `stop_stage` (1159)
     calls it instead of its inline test.
   - `_merge_run` (549): drop a new attempt when `_stop_in_flight(stored)` or
     `_sending(stored)`.
   - `_reserve_stop` (1100): before the `queued` branch, `_sending(entry)`
     returns `("stop_in_progress", None)`.
   - `start_sequence` (980): one loop over `SEQUENCE` that refuses with
     `_stopping` when `_stop_in_flight(entry)`, or `_being_sent` when
     `_sending(entry)`, before anything is queued.
   - New `_claim(store, card, stage, *, advancing)` returning the card to send
     from, or the result that says why not. One `update_stage_runs` mutate, in
     this order: entry `_sending`: the `_being_sent` refusal. Card did not see
     the entry as queued: allow, write nothing, return `card`. Current
     `(status, run_id, revision)` differs from the seen one: not dispatched,
     reason `superseded: the stage changed while it was being dispatched`.
     `advancing` and `_sequence_blocks(runs, stage)`: the same. Else set
     `claimed_at`, keep the revision, return the written card.
   - New `_sequence_blocks(runs, stage)`: an earlier stage is `queued`, or any
     stage is `dispatched`, `failed`, `stopping` or `stopped`.
   - `_send` (711): after the `_stop_in_flight` check call `_claim`. On a
     result, return it with `target_service` and `unclaimed: True`. Then, for a
     queued attempt, when `_send_window_over(claimed_at)` return not
     dispatched, writing nothing. Use the claimed card from here:
     `_write_runs` compares against it. `_send` takes `advancing: bool = False`.
   - `dispatch_stage` (908) takes `advancing: bool = False` and passes it on.
   - `_advance` (1346): `dispatch_stage(..., advancing=True)`. When
     `result.pop("unclaimed", False)`, return the stored card and do not call
     `on_dispatch`.
   → verify by `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py tests/test_card_stage_actions.py tests/test_dispatch_receipt.py`
   (the polling tests pass after step 4)
   Deps: none
   Traps: `mutate` must not call the store. The claim must not bump the
   revision: tests and receipts read it. Run pytest with a temporary `HOME`.
   Skills: none

3. Settle from a listing.
   - red: `pytest -q -o pythonpath="apps/backend tests" tests/test_card_poll_settle.py -k "polled or settle or deleted or tenant"`
   - `cards.py`, before `def list` (946): `stage_run_cards()` returns
     `(card, soft_deleted)` for every row of
     `view._select(include_deleted=True).where(CardRow.stage_runs.cast(String) != "{}")`,
     with `view = copy.copy(self); view._tenant = None`.
   - `card_intake.py` `_send`: add `"listed_id": _listed_id(body)` to the
     dispatched entry, always, even when None. `_listed_id` returns
     `task_id or session_id or spec_id` of a dict body, as str.
   - `card_intake.py`, before `_settle` (1302): `_RECORD_SLICE`,
     `_polled_status(runs)` (the status rule under Design decisions; returns
     `{}` or `{"status": ...}`) and `_write_polled_status(store, card)` (one
     locked write of `_polled_status`).
   - `_settle`: add `polled: bool = False`; when True, `mutate` adds
     `_polled_status(runs)` to the card fields. Add
     `applied: list[str] | None = None`, cleared at the start of `mutate` and
     filled with each stage it settles. `apply_status` is not changed.
   - `_POLL_GRACE = timedelta(minutes=10)` and
     `_held(store, card, stage, entry, result) -> bool`. One
     `update_stage_runs` mutate keeps `entry["polled"] = {run_id, result,
     since}`; a different result or none replaces it (None clears it). It
     writes nothing unless the entry is still `dispatched` or `stopping` with
     the same `run_id`; nothing for the same result again; nothing when there
     is no result and no sighting. The revision is not changed. True when
     `now - since >= _POLL_GRACE`. Return early, without the lock, when there is
     neither a result nor a `polled` value.
   - At the end: `_listed_ids(card, stage, entry)` (the entry's `listed_id`,
     `upstream_id`, `ref`, `ref` without `af-`/`pf-`, and `card.card_key` for
     TFactory); `_fresh(entry, item)`; `_in_flight(cards)`; and
     `apply_polled(cards, items, *, settings, transport, on_dispatch)`:
     index all items by `(service, task_id)`, unfinished ones too; return early
     when there are none; count the ids of every stage record of every card,
     soft-deleted ones too; for each in-flight entry of a live card take the
     items of its service whose `task_id` is in its ids; skip unless there is
     exactly one and only one record claims that id; for TFactory skip unless
     the entry has an `upstream_project` equal to the item's `project_id`;
     `store = cards.scoped(card.tenant_id)`; build
     `WorkItem(correlation_key=card.correlation_key or card.card_key).model_copy(update={service.value: ServiceState(task_id=..., status=item.result)})`;
     `result = item.result if _fresh(...) else None`; skip unless `_held(...)`;
     `_settle(..., applied, polled=True)`; skip unless this stage is in
     `applied`; call `_advance` when `"listed_id" in entry`; then
     `_write_polled_status`, because `_advance` writes its own status. Catch
     and log per card, with `sanitize_log`.
   → verify by `tests/test_card_poll_settle.py` (the polling tests pass after
   step 4)
   Deps: 1, 2
   Traps: ruff limits branches to 12, hence `_in_flight`. mypy strict: do not
   pass `**{service: state}` to `WorkItem`. Card keys are unique only per
   tenant, so never update by key through an unscoped store.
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
   `---`): a short subsection "When the completion event is lost": only the poll
   loop, not refresh; only finished or failed results; after 10 minutes; only
   the current attempt; TFactory only for the project it was sent to; a card
   dispatched earlier is finished and needs `run` again; `stop` and `run` are
   refused while a stage is being sent, for at most 15 s if the sender died.
   → verify by reading the diff
   Deps: 4
   Traps: none
   Skills: none

6. Refresh the card model evidence. The manager runs this after the code
   commit. `card_intake.py` and `cards.py` are covered by
   `model-cfactory-card-lifecycle`, so it is stale and gate tests in
   `tests/test_card_lifecycle_model.py` fail. After the code is committed (and
   after any later rebase), run
   `factory verify run model-cfactory-card-lifecycle --note 'polled results
   settle stages and every send claims its queued stage (CFactory#673); no
   lifecycle rule changed'`, then commit `verify/ledger.tsv` and
   `verify/history.tsv`. Setup is in `docs/guides/planning-board.md`,
   "Updating the evidence". The model itself does not change: it has no time and
   no stops, and the claim is a queued stage for at most 15 s. Admission
   (`refuse_reason`), `pending_stages` and `card_status_for` are unchanged. If
   the model does not hold, stop and return to the spec.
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

Expected: the new file passes (78 tests); on the old code 74 of them fail, many
only because the new functions do not exist, and so does the changed receipt
test. The whole suite has no failure that `dev` does not have.
`test_run_refuses_cfactory_from_outside_the_snapshot` fails on plain `dev` too.
Four gate tests in `tests/test_card_lifecycle_model.py` report `stale` until
step 6.

Guard check done in the trial: each guard was removed alone and a test failed
(the claim's three checks and four sequence states, the stop, run and requeue
refusals, the send window, the lapse, the audit skip, both soft-delete rules,
the tenant scope, and the four parts of the status rule).

## Rollback

Revert the PR. The extra `stage_runs` keys (`listed_id`, `claimed_at`,
`polled`) are ignored by the old code. Stages already settled and stages already dispatched
stay as they are.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_card_poll_settle.py tests/test_dispatch_receipt.py` on the old code → 75 failed, 45 passed
- 1: `pytest tests/test_card_poll_settle.py` → 79 passed
- 2 red: `pytest tests/test_dispatch_receipt.py` with the new expectation on the old code → failed
- 2: `pytest -k "claim or stop or person"` → passed
- 3 red: `pytest tests/test_card_poll_settle.py` on the old code → 74 failed, 4 passed
- 3: `pytest -k test_a_polled_status_is_the_one_an_event_leaves` → passed
- 4 red: `pytest -k test_the_poll_loop_settles` on the old code → failed
- 4: the whole suite in four parts → 2321 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which also fails here on plain dev)
- 5: docs/guides/planning-board.md
- 6: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest -k test_a_polled_result_finishes_the_stage` → passed
- O2: `pytest -k test_a_claim_checks_the_whole_sequence` → passed
- O3: `pytest -k test_a_result_from_an_earlier_run_is_ignored` → passed
- O4: `pytest -k test_an_attempt_from_before_the_deploy_settles_without_dispatching` → passed
- O5: `pytest -k test_a_polled_status_is_the_one_an_event_leaves` → passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 the TFactory project is not checked and ambiguity counts only stages in flight => fixed (85cc778b90)
- agy-plan r1 F2 a kept sighting is written without checking the attempt under the lock => fixed (85cc778b90)
- agy-plan r1 F3 the status write can turn a blocked card into done => fixed (85cc778b90)
- agy-plan r1 F4 the claim has no send window => fixed (85cc778b90)
- agy-plan r1 F5 old line numbers and outcome rows without an id => fixed (85cc778b90)
- agy-plan r2: 6 findings
- agy-plan r2 F1 [blocker] the claim does not check the other stages => fixed (b3a4712d8a)
- agy-plan r2 F2 a stop during a send leaves paid work running => fixed (b3a4712d8a)
- agy-plan r2 F3 the polled status differs from the one an event leaves => fixed (b3a4712d8a)
- agy-plan r2 F4 soft-deleted cards do not count for ambiguity => fixed (b3a4712d8a)
- agy-plan r2 F5 the write is unscoped when multi-tenant is off => fixed (b3a4712d8a)
- agy-plan r2 F6 outcome ids are out of order => fixed (b3a4712d8a)
- agy-diff r1: 3 findings
- agy-diff r1 F1 the guide leaves out the TFactory project match => fixed (42ecacd908)
- agy-diff r1 F2 the settle hook also runs without a store => fixed (42ecacd908)
- agy-diff r1 F3 the internal "unclaimed" key reaches the answer of a stage action => fixed (42ecacd908)

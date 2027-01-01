---
status: approved
issue: 779
tiers:
  1: "standard — the event says 'tests rejected', with regression tests"
  2: "standard — the poll path reads the counts before it finishes a test"
  3: "standard — a person accepts by moving the card to Done"
  4: "standard — the existing confirm-first Reject also sends rejected tests back"
  5: "light — text on the card chip and one button gate, with tests"
reviewers:
  - codex (diff)
files:
  - tests/test_chain_replay.py
  - plan/2027-01-01-779-rejected-tests.md
  - apps/backend/cfactory/models.py
  - apps/backend/cfactory/status_taxonomy.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/progress.py
  - apps/backend/cfactory/adapters/tfactory.py
  - apps/backend/cfactory/actions.py
  - apps/backend/cfactory/upstream_ws.py
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/TaskActions.tsx
  - apps/frontend-web/src/cards.test.tsx
  - apps/frontend-web/src/TaskActions.test.tsx
  - apps/frontend-web/src/api-contract.json  # only if the contract test asks
  - openapi.yaml  # only if the schema gate asks
  - tests/test_tfactory_outcome.py
  - tests/test_card_poll_settle.py
dependencies: []
---

# Plan: a card with rejected tests is not simply Done (#779)

## Why

TFactory reports `outcome: success` for a finished run when at least one test was
accepted or flagged, also when others were rejected (`_status_verdict`,
`TFactory/apps/backend/agents/triager.py:644`). CFactory reads only `outcome`
(`models.py:342`), so such a card goes to Done and looks clean.

The counts do arrive. The completion event carries `evidence` (`verdicts`,
`accepted`, `flagged`, `rejected`) since June 2026 (`triager.py:843`), but
`CompletionEvent` drops the field. The task list sends `outcome` only. The task
route `GET /api/tfactory/tasks/{spec}` has `status_json.rejected_count`.

## Proposed outcome

- **O1.** A test run with `rejected > 0` leaves the card in Blocked, and the card
  says "tests rejected: R of V". Flagged tests alone change nothing.
- **O2.** The same holds when the event is lost and the poll finishes the stage.
- **O3.** A person can accept: moving the card to Done stays Done.
- **O4.** A person can send it back with the task's existing Reject button.
- **O5.** Cards already Done, and events without counts, behave as today.

## Design

An event with `outcome: success` and `rejected > 0` is a verify that did not
pass: the status becomes `verify_failed_tests_rejected` and `halt_reason` holds
the counts. The #716/#767 code then does the rest (stage failed, card Blocked,
poll cannot turn it back, a later clean run finishes it).

No automatic hand-back. No new card column.

Rejected: a flag on a `done` stage (every status mapping would need to read it);
reading the counts from the list (TFactory does not send them, and changing
TFactory is not needed).

Older TFactory without `evidence` (or a task route without `rejected_count`):
no counts, so the card goes to Done as today. Nothing is guessed.

Known limits: a run with no stage record on the card (not sent by Run/Test and
not adopted) shows Blocked but has nothing to record an acceptance on, so a later
event can block it again. "Send back" fixes in AIFactory; the card stays Blocked
until a new test run of that task passes, or a person presses Test.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 rejected tests block with counts | event tests in tests/test_tfactory_outcome.py | pre-merge |
| O2 lost event | tests/test_card_poll_settle.py | pre-merge |
| O3 accept stays | test: move to done, then replay and poll | pre-merge |
| O4 send back | test of propose_reject_review and the button gate | pre-merge |
| O5 unchanged otherwise | test: flagged only, no evidence, non-integer count | pre-merge |

## Steps

1. `models.py:224-345`: add `evidence: dict[str, Any] | None = None`. In
   `_apply_outcome`, for TFactory with `outcome == "success"` and an `int`
   `evidence["rejected"] > 0`: status from `verify_status(status,
   "tests_rejected")`; if the status changed, set `halt_reason` to
   "tests rejected: R of V (A accepted, F flagged)".
   `status_taxonomy.py:116`: add `"tests_rejected": "verify_failed_tests_rejected"`.
   → verify by `pytest tests/test_tfactory_outcome.py`
   Deps: none
   Traps: `worker` phases are not finished statuses; leave them alone.
   Skills: none
2. `adapters/tfactory.py`: `rejected_reason(task_id, project)` reads
   `status_json` from the task route and returns the same text, or None.
   `card_intake.apply_polled` (`:3281`) asks it only when it is about to finish a
   TEST stage as done; a reason makes the status
   `verify_failed_tests_rejected`; an `AdapterError` leaves the stage in flight
   for the next poll. Pass it from `progress.py:238` through
   `card_ops.settle_polled`.
   → verify by `pytest tests/test_card_poll_settle.py`
   Deps: 1
   Traps: one shared text builder for steps 1 and 2.
   Skills: none
3. `card_ops.update_card`: after a write with `status == "done"`, if the card's
   test record is `failed` with a `verify_failed_tests_rejected` detail, set it
   `done`, `accepted: True`, detail "…, accepted by <actor>" (one locked
   `update_stage_runs`). In `card_intake.apply_status` `status_for`, an accepted
   test reads as completed. In `_settle`, a new failure writes `accepted: None`,
   so a newer rejected run blocks again; a replay of the accepted one is not
   newer (`_late_result`).
   → verify by a test: accept, replay, newer rejection
   Deps: 1
   Traps: `_merge_run` keeps old keys of the same attempt.
   Skills: none
4. `actions.py:247` `propose_reject_review`: when the TFactory status is
   `verify_failed_tests_rejected`, target the AIFactory task with
   `apply-correction` (same payload, the counts in the note).
   → verify by a proposer test
   Deps: 1
   Traps: propose only; nothing runs without the person's confirm.
   Skills: none
5. `CardParts.tsx` stage chip: for a failed test with rejected tests show
   " · tests rejected: R of V (Done accepts)". `TaskActions.tsx` gate: Reject is
   enabled for such a task. → verify by `npm test` for the two files,
   `npm run typecheck`, `npm run build`
   Deps: 1, 4
   Traps: prettier; `taskState.ts` already reads `failed` tokens.
   Skills: none

## Tests

`PYTHONPATH=apps/backend pytest tests/test_tfactory_outcome.py
tests/test_card_poll_settle.py tests/test_card_stage_rerun.py` (temp HOME), the
two vitest files, ruff and the per-file ratchet.

## Rollback

Revert the commit. Stored records keep working: the status is an ordinary
failed one.

## Deviations

- The task-route method is `rejected_tests` (counts); the shared text builder
  `rejected_reason` is in `status_taxonomy.py`.
- Review round 1: the acceptance is written by `store.update` together with the
  column (`accepted_runs` replaces `accept_rejected_tests`); the poll's rejects
  are also recorded on the work item (`progress._record_rejects`); the relay
  (`upstream_ws.py`) forwards `evidence`; a test stage reads done only from the
  poll's check or TFactory's own event.
- A person's Done is refused (409 `verdict_changed`) when the verdict changed
  since it was read.
- `api-contract.json` is regenerated (`evidence` added). `openapi.yaml` unchanged.

## Evidence

Red before the code: backend 55 failed, 90 passed (`test_tfactory_outcome.py`,
`test_card_poll_settle.py`; some poll failures are only the new `rejected=`
argument); frontend 2 failed, 94 passed.

- 1: `pytest tests/test_tfactory_outcome.py tests/test_card_poll_settle.py tests/test_card_stage_rerun.py` → 193 passed
- 2: same run, lost-event and poll-loop tests → passed
- 3: same run, accept, replay and newer rejection → passed
- 4: same run, reject proposer → passed
- 5: `npx vitest run` → 417 passed; typecheck and build ok; lint 238 warnings (limit 239), 0 errors
- O1: event tests with the real counts 22/1/1 and 14/0/2 → passed
- O2: lost-event tests in test_card_poll_settle.py → passed
- O3: accept, then replay and poll → stays done
- O4: propose_reject_review test and TaskActions.test.tsx → passed
- O5: flagged only, no evidence, "2" and true counts → stays done
- Wider run (card, outcome, actions, progress, contract files): 1091 passed, 7 failed;
  one was the stale api-contract.json (regenerated), six the model tests
  (factory-cli not visible to `python -I`). With factory-cli installed: 3 fail,
  card model evidence stale until it is recorded on a commit.
- `scripts/model_check_cfactory_card.py` on this code, not recorded → exit 0
- ruff: only findings already in test_card_poll_settle.py; per-file ratchet: no new violations

## Review triage

Codex round 1: red 6 failed, 146 passed (F3 red because the recorder did not
exist yet); after, 152 passed.

- codex-diff r1 F1 relay drops `evidence` => fixed (apps/backend/cfactory/upstream_ws.py)
- codex-diff r1 F2 unrelated event settles an unchecked test => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F3 polled rejection only on a temporary item => fixed (apps/backend/cfactory/progress.py)
- codex-diff r1 F5 column and verdict in two writes => fixed (apps/backend/cfactory/card_ops.py)
- codex-diff r1 F6 delayed event of the accepted run blocks again => fixed (apps/backend/cfactory/card_intake.py);
  limit: TFactory's event names no run, so an accepted card ignores a failure
  with the same counts; a new run from Run or Test is a new attempt.

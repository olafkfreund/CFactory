---
status: approved
issue: 669
tiers:
  1: "standard - local new logic on the lost-write path: no lock, write or send decision changes, and a regression test covers it"
  2: "light - one guide paragraph"
  3: "light - records the card model evidence, with an existing CI check"
reviewers:
  - agy (plan) # default plan reviewer, a second provider on a race path
  - agy (diff) # independent check of which sends get flagged
files:
  - plan/2026-12-23-669-orphaned-dispatch.md
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_ops.py
  - tests/test_orphaned_dispatch.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
---

# Plan: name the upstream task no record points at (CFactory#669)

## Why

A send can be accepted upstream and then lose its write to the card. `_send`
answers "superseded" and drops the upstream task id, so nobody can find the task
to stop it. #673 claims every send, but it did not close all the ways:

- A stage that is not queued is claimed by nobody: `_claim` returns without
  writing, so two callers both send. #673 says so under "Not covered".
- A claim lapses after 15 s. A send can take longer (10 s timeout per network
  operation, and follow-up requests), so a second caller sends the same attempt.
- A stop of a queued stage after the lapse marks it stopped while the send is
  still out.
- The card is deleted while the request is out.

Reproduced on `dev`: five of the six cases in `tests/test_orphaned_dispatch.py`
fail with no `orphaned_upstream_id`; the audit entry is a `dispatch_card` entry
keyed by the card, with no upstream id. The stop-after-lapse way is read from the
code; no test drives it.

## Proposed outcome

- **O1.** When the upstream accepted a send and no stage record keeps it, the
  audit trail names the upstream id and the card, and so does the stage result.
- **O2.** A task that the stage's live record names (dispatched, done or
  stopping) is not reported.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Make the orphan visible. Do not stop it: the upstream may answer two sends
  with one task, or another card may use it.
- One place: the superseded return of `_send`. Every dropped write of an
  accepted send goes through it. A write that raises does not (see below).
- The id is `_listed_id(body)` (what the upstream's task list shows), else the
  correlation ref. It is not reported only when the stage's current entry is
  dispatched, done or stopping and holds it as `upstream_id`, `listed_id` or
  `ref`. History does not count: TFactory answers with the `spec_id` it was
  sent, the card key, so every TEST attempt of a card has one id. A deleted
  card's stale copy never holds a live entry, because a live stage is not sent
  again.
- `record_dispatch` writes that one entry as kind `orphaned_dispatch`, with the
  id as `correlation_key` (cut to the column's 128 characters) and the card key
  at the end of `endpoint`. No new column, table or route. A deleted card has no
  stage record to hold the id, so the audit trail is the place.
- The result key `orphaned_upstream_id` reaches the caller of a stage action
  with the rest of the stage result.

Not covered:

- A send that times out after the upstream accepted it, and a restart between the
  answer and the write. No id can be recorded; both need an idempotency key on the
  upstream side.
- The record write raises (database error, or the caller lost the role during the
  send: `update_stage_runs` runs `_card_write_check`). `_send` does not catch it,
  so the id is lost. Unchanged from `dev`.

Preventing the double send of a stage
that is not queued is also not part of this change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a lost send is named | `test_the_losing_send_leaves_its_upstream_id`, `test_a_card_deleted_during_the_send_leaves_the_upstream_id`, `test_an_id_only_an_earlier_attempt_holds_is_an_orphan` | pre-merge |
| O2 a live recorded task is not reported | `test_an_id_the_record_already_holds_is_not_an_orphan` | pre-merge |

## Steps

1. Code and tests.
   - `card_intake.py`: in the superseded return of `_send`, set
     `orphaned_upstream_id` to `_listed_id(body) or ref` unless the stage's
     current entry in `written` is live and holds that id.
   - `card_ops.py` `record_dispatch`: with that key, use kind
     `orphaned_dispatch` and `correlation_key=orphan[:128]`.
   - `tests/test_orphaned_dispatch.py`: two senders (not queued; queued with a
     lapsed claim), a delete during the send (task id answer, and a long
     `correlation_key` only answer), a deleted TEST retry whose id is in history,
     one task id for both sends with the record dispatched, done and stopping.
   - verify by `pytest -q -o "pythonpath=apps/backend tests" tests/test_orphaned_dispatch.py tests/test_dispatch_receipt.py tests/test_card_stage_actions.py tests/test_card_poll_settle.py tests/test_card_intake.py`
   - Deps: none
2. `docs/guides/planning-board.md`, "Dispatch receipt": a paragraph on
   `orphaned_upstream_id` and `orphaned_dispatch`, what to do with it (a
   TFactory id also needs its project to be stopped), and which sends leave no id. The repository keeps no changelog, and `openapi.yaml` does
   not list audit kinds or stage result keys.
   - verify by reading the diff
   - Deps: 1
3. The manager runs this after the code commit (and after any later rebase):
   `factory verify run model-cfactory-card-lifecycle --note 'a lost send is
   named in the audit trail (CFactory#669); no lifecycle rule changed'`, then
   commit `verify/ledger.tsv` and `verify/history.tsv`. Setup is in
   `docs/guides/planning-board.md`, "Updating the evidence". The model does not
   change. If it does not hold, stop and revise this plan.
   - verify by `pytest -q -o "pythonpath=apps/backend tests" tests/test_card_lifecycle_model.py`
   - Deps: 1

## Tests

From the repository root, with a temporary `HOME`:

```bash
pytest -q -o "pythonpath=apps/backend tests" tests/test_orphaned_dispatch.py
pytest -q -o "pythonpath=apps/backend tests" tests
```

Expected: the new file passes (6 tests); on the old code 5 fail and the
"already holds" case passes. Until step 3, three gate tests in
`tests/test_card_lifecycle_model.py` report `stale`.
`test_run_refuses_cfactory_from_outside_the_snapshot` fails on plain `dev` too.

## Rollback

Revert the PR. Audit entries already written stay; the old code reads any kind.

## Deviations

- Step 1: the check also compares the TFactory project. The plan compared ids
  only, so a test task with the same id in another project was not named. The
  id is given as `<project>:<task>` when the answer named the project. Found by
  the code review; two test cases added.
- Step 1: the retry test now holds the id in the history as well.
- Counts in the plan text are from the trial; the final numbers are under
  Evidence.

## Evidence

- 1 red: `pytest tests/test_orphaned_dispatch.py` on the old code → 6 failed, 4 passed
- 1: `pytest tests/test_orphaned_dispatch.py` → 10 passed; the test files that use card_intake or card_ops → 1051 passed
- 1: `pytest tests` → 2339 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on plain dev on this machine too)
- 1: `scripts/ratchet_lint.py` with ruff and with mypy → PASSED
- 2: docs/guides/planning-board.md
- 3: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_orphaned_dispatch.py` → passed, red on the old code
- O2: `pytest tests/test_orphaned_dispatch.py -k already_holds` → passed

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 the guide does not say that stopping a TFactory task needs its project => fixed (d1c810993a)
- agy-plan r1 F2 only the dispatched state of a live record is tested => fixed (d1c810993a)
- agy-diff r1: 4 findings
- agy-diff r1 F1 A lost test task with the same id in another TFactory project is not named => fixed (86375744bd)
- agy-diff r1 F2 The retry test does not hold the id in the history => fixed (86375744bd)
- agy-diff r1 F3 The three not-an-orphan cases pass without the change => rejected: they guard against a false report, which the old code could not make
- agy-diff r1 F4 Two test counts in the plan text are from the trial => fixed (86375744bd)
- agy-diff r2: 2 findings
- agy-diff r2 F1 The project from the answer is checked only when it is stored => fixed (4f6acc8b77)
- agy-diff r2 F2 A lost send stays unnamed when only one side names its project => rejected: reporting it could name a live task as lost, and records without a project are from before #672

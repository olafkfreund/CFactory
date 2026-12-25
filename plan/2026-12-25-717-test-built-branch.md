---
status: approved
issue: 717
spec: spec/2026-12-25-717-test-built-branch.md
tiers:
  1: "heavy - money: decides which code a paid verification runs; the branch name is another service's convention with no live check"
  2: "light - one guide section"
  3: "light - reruns the recorded model, no code"
reviewers:
  - agy (plan)   # second provider checks that no path still tests the default branch
  - agy (diff)   # independent check of the send and re-run paths
files:
  - apps/backend/cfactory/card_intake.py
  - tests/test_card_stage_build_branch.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-25-717-test-built-branch.md
  - spec/2026-12-25-717-test-built-branch.md
  - plan/2026-12-25-717-test-built-branch.md
dependencies: []
---

# Plan: a card's test stage verifies the branch its card built

CFactory, branch off `dev`. The PR says `Closes #717`.

The test ingest names no branch, so TFactory verifies the default branch, where
the unmerged build is not. AIFactory's completion event names no branch, commit
or PR. CFactory stores `<project>:<spec>` as the code attempt's `upstream_id`,
and AIFactory's branch for it is `aifactory/<spec>`. TFactory's ingest takes `ref`
or `source_branch`, and a branch it cannot fetch is not run or refused, never
replaced by the default branch. CFactory sends the branch as `ref`, not
`source_branch`: with the latter TFactory also pushes its tests to the branch and
keeps it as the project's clone branch.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Done when

| Outcome | Check | When |
| ------- | ----- | ---- |
| O1 button, MCP, sequence and queued sends carry the branch as `ref` | `tests/test_card_stage_build_branch.py` | pre-merge |
| O2 unknown branch sends nothing and says so | same file | pre-merge |
| O3 no re-run of a test without this branch | same file | pre-merge |
| O4 a done code record with no sent attempt (hand-written only) is unchanged | same file | pre-merge |

## Steps

Run tests from the repo root with a temporary `HOME` and
`-o pythonpath=apps/backend`.

1. Tests first: add `tests/test_card_stage_build_branch.py` (fixtures from
   `test_card_stage_actions.py`, `_marked` from `test_card_stage_rerun.py`).
   It also proves that a test attempt keeps its own `ref` (event and poll both
   settle it) and that a card with no sent code stage can be stopped and re-run.
   9 of its 11 cases fail on `dev`; the other 2 hold O4. Then in `apps/backend/cfactory/card_intake.py`:
   - `_NO_BUILD_BRANCH` beside `_RERUN_NOTE` (about line 714), the detail text
     for an unknown branch.
   - `_build_branch(code, project_id, repository_id)` above `_relay_dispatch` (about line
     874): the spec id is `upstream_id` after the `:`, or all of it when it has
     no `:` (the existing test harness answers `task-7`, so those tests stay
     green unchanged). None when the spec id is empty, when a part before the
     `:` differs from the test payload's `project_id`, or when the code entry's
     `repository_id` is set and differs. `upstream_id` is written as a string or
     None, so no type check is needed.
   - `_relay_dispatch`, `Stage.TEST`: if the code entry has `dispatched_at` or
     `upstream_id`, derive the branch. None returns
     `({"ok": False, "status_code": 0}, None, _NO_BUILD_BRANCH)`, which `_send`
     records as a failed attempt and blocks the card. Else copy the action with
     `ref` in the payload and set `identity["build_ref"]`. Never
     `source_branch`. Not `identity["ref"]`: a stage record's `ref` is the
     upstream's own id, which events, polls and card scoping match on, and
     `identity` is unpacked over the record.
   - `_send_again`: before the `_built_since` check, refuse Recover when
     `earlier.get("build_ref") != identity.get("build_ref")`.
   - Traps: put nothing in `prepare_stage`, because a queued attempt and a
     re-run are decided at send time. A bare `{"status": "done"}` code entry
     (used by `test_dispatch_receipt.py`, `test_scoped_reads.py`) was never
     sent and must stay unchanged.
2. `docs/guides/planning-board.md`: a section "Which code the test stage
   verifies" before "Stopping a running stage from the board", and the Recover
   bullet about sending again.
3. Rerun `model-cfactory-card-lifecycle` (`factory verify`, never by hand) so
   `verify/ledger.tsv` and `verify/history.tsv` match the new `card_intake.py`.
   Until then three cases of `tests/test_card_lifecycle_model.py` fail as stale.

## Tests

The new file, `tests/test_card_*.py`, `tests/test_cards_api.py`,
`tests/test_dispatch_receipt.py`, `tests/test_scoped_reads.py`, then all of
`tests`. `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on
`dev` on this machine.

## Rollback

Revert the merge commit. The key `build_ref` on a test entry is ignored by the
old code.

## Deviations

## Evidence

- 1 red: `pytest tests/test_card_stage_build_branch.py` on dev → 9 failed, 2 passed
- 1: `pytest tests/test_card_stage_build_branch.py` → 11 passed
- 1: `pytest tests` in four parts → 2665 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev here too)
- 2: docs/guides/planning-board.md
- 3: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_stage_build_branch.py` → 11 passed
- O2: `pytest tests/test_card_stage_build_branch.py` → 11 passed
- O3: `pytest tests/test_card_stage_build_branch.py` → 11 passed
- O4: `pytest tests/test_card_stage_build_branch.py` → 11 passed

## Review triage

Three read-only reviews of the draft and trial (design, operations, proof).

- Fixed: `source_branch` made TFactory push tests to the build branch and keep
  it as the project's clone branch. The send now uses `ref`.
- Fixed: a build in another AIFactory project is now an unknown branch.
- Fixed in guide and spec: recovery after a not-run result, and the card test
  after a merge that deleted the branch.
- Resolved by `ref`: an unpushed branch no longer fails the send with HTTP 502.
- Left: an unsent attempt reads `dispatch failed: HTTP 0 (...)`, the existing
  form for a send with no answer; the text after it says nothing was sent.

- agy-plan r1: 3 findings
- agy-plan r1 F1 [blocker] branch stored under `ref` overwrites the upstream id on the test record => fixed (apps/backend/cfactory/card_intake.py: now `build_ref`; tests/test_card_stage_build_branch.py proves event and poll settling and stop/re-run without a sent code stage)
- agy-plan r1 F2 [blocker] harness id `task-7` has no ':' so existing stage tests would block => rejected: `_build_branch` uses rpartition and takes a bare id as the spec id, so it returns `aifactory/task-7`; test_card_stage_actions.py and test_card_stage_rerun.py pass unchanged with the tried fix (the plan and spec state this rule)
- agy-plan r1 F3 plan and spec differ on a None repository_id; reject empty or non-string id => fixed (spec/2026-12-25-717-test-built-branch.md item 3 matches the plan; an empty spec id already returns None, and `upstream_id` is only written as str or None, so no new check)
- agy-diff r1: 0 findings

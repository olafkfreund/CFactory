---
status: draft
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
| O4 a card with no sent code stage is unchanged | same file | pre-merge |

## Steps

Run tests from the repo root with a temporary `HOME` and
`-o pythonpath=apps/backend`.

1. Tests first: add `tests/test_card_stage_build_branch.py` (fixtures from
   `test_card_stage_actions.py`, `_marked` from `test_card_stage_rerun.py`).
   7 of its 8 cases fail on `dev`. Then in `apps/backend/cfactory/card_intake.py`:
   - `_NO_BUILD_BRANCH` beside `_RERUN_NOTE` (about line 714), the detail text
     for an unknown branch.
   - `_build_branch(code, project_id, repository_id)` above `_relay_dispatch` (about line
     874): the spec id is `upstream_id` after the `:`; None when there is none,
     when the part before the `:` differs from the test payload's `project_id`,
     or when the code entry's `repository_id` is set and differs.
   - `_relay_dispatch`, `Stage.TEST`: if the code entry has `dispatched_at` or
     `upstream_id`, derive the branch. None returns
     `({"ok": False, "status_code": 0}, None, _NO_BUILD_BRANCH)`, which `_send`
     records as a failed attempt and blocks the card. Else copy the action with
     `ref` in the payload and set `identity["ref"]`. Never `source_branch`.
   - `_send_again`: before the `_built_since` check, refuse Recover when
     `earlier.get("ref") != identity.get("ref")`.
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

Revert the merge commit. The key `ref` on a test entry is ignored by the old
code.

## Deviations

## Evidence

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

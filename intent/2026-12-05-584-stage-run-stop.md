---
status: approved
issue: 584
author: olafkfreund
---

# Intent: Run identity on stage_runs and an exact-run stop tool

## Problem

RFactory (olafkfreund/RFactory#28, slice 2) lets a person approve stopping a
plan, code or test stage of a card. CFactory cannot carry that out today:

- No MCP tool or REST route stops a queued or running stage.
- A `stage_runs` entry has no id for the attempt. Its `ref` is the output of
  `_upstream_key` (`apps/backend/cfactory/card_intake.py`), which can be a
  correlation key such as `af-<task_id>`, so it cannot address the upstream
  stop call, and a second attempt of the same stage looks the same as the first.
- `_settle` flips whatever entry is `dispatched`, and `_advance` then sends the
  next queued stage. A stop that is not recorded on the entry would be undone
  by the next completion event.
- `CardStore.update` writes the whole `stage_runs` value with no check of what
  it replaces, so a check followed by a write can lose a concurrent change.

## Proposed outcome

- Every queued or dispatched `stage_runs` entry carries a CFactory-issued
  `run_id` (new for each attempt) and a `revision` that rises on every change
  to that entry. Both are visible in `cfactory_get_card`.
- `cfactory_stop_card_stage({repository_id, card_key, stage, run_id,
  expected_revision})` and its REST twin stop exactly the named attempt. The
  check and the reservation happen in one transaction, later stages are held
  before the call answers, and the cancellation is sent to that attempt's own
  upstream task. The answer repeats the identity with `stop_accepted`,
  `stopped` or `refused`, and a stable reason.
- A read by `(repository_id, card_key, stage, run_id)` answers for that
  attempt even after a newer attempt has replaced it, so a client can confirm
  `stopped` after `stop_accepted`.
- The existing plan, code, test and run tools resume a stopped card: they
  start a new attempt with a new `run_id` and skip stages already done.

## Affected users and systems

- RFactory, the first caller, and any MCP or REST client of the board.
- CFactory backend: `card_intake.py`, `cards.py`, `card_ops.py`, `actions.py`,
  `mcp.py`, `routes_cards.py`; the cockpit's card schema (`api.ts`), which
  rejects a card whose stage status it does not know.
- Upstream factories only through their existing
  `POST /api/tasks/{task_id}/stop` route. No upstream change in this issue.

## Constraints

- Must not be replaced by stopping the whole card, rejecting the review,
  deleting the task, or a client-side check followed by a separate send.
- Entries written before this change have no `run_id`. They must still read
  and settle. No migration: `stage_runs` is a JSON column.
- REST and MCP stay in parity (`tests/test_board_parity.py`).
- #583 (write-back matched to the exact attempt, repository scope) and #617
  (model check of stage admission) change the same functions. This issue adds
  only the run-id and stop-state guards and leaves the rest to them.
- No live-cluster, secret or gitops step.

## Open questions

- PFactory has no stop route for a plan session
  (`/api/plan/sessions/{sid}/...` has approve, reject and process only). The
  spec proposes that stopping a running plan stage answers `stop_accepted`,
  holds later stages at once, and becomes `stopped` when the session ends. A
  PFactory stop route would be a follow-up issue. The owner may prefer to
  refuse instead.
- An upstream `404 Task is not running` on stop: the spec proposes to record
  `stopped` for AIFactory (its check covers every replica and Job) and to
  keep `stopping` for TFactory (its check covers one replica only) until a
  terminal event arrives. The owner may prefer one rule for both.
- Approval: the spec takes the person's approval on the RFactory page as the
  human gate and applies CFactory's existing gate for stage tools (write
  scope plus audit entry). The plan reviewer read AGENTS.md's
  human-in-the-loop rule as requiring CFactory to verify that approval
  itself. The owner decides.

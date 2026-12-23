---
status: approved
issue: 667
author: olafkfreund
---

# Intent: a dispatch receipt on the writes that start or queue a stage attempt (CFactory#667)

## Problem

RFactory #22 (elevated calls) wants "revoking a grant stops the builds that grant
started". `cfactory_stop_card_stage` stops one exact attempt, named by
`repository_id`, `card_key`, `stage`, `run_id` and `expected_revision` (#584). A
caller cannot learn that identity for the attempt its own write started:

- `card_intake._send` creates the `run_id` and writes it under the card lock, but
  its result leaves it out (`apps/backend/cfactory/card_intake.py:698-784` at dev
  a73242b).
- `card_ops._finish_stage_action` re-reads the card for the reply
  (`apps/backend/cfactory/card_ops.py:898-901`), so the `stage_runs` it shows may
  already belong to another writer's attempt.
- A card write (create, update, move) returns only the card, whether or not its
  intake dispatched.
- Two callers that dispatch the same queued attempt both get `dispatched: true`,
  although only one of the two upstream tasks is on the record.

A caller that guesses from the re-read card can stop someone else's run, or fail
to stop its own.

## Proposed outcome

- **O1.** The replies of `cfactory_plan_card`, `cfactory_code_card`,
  `cfactory_test_card`, `cfactory_run_card` and their REST twins carry a top-level
  `dispatch_receipt`: `null` when the call started and queued nothing, otherwise a
  non-empty list of `{stage, run_id, revision, repository_id, status}` with
  `status` `dispatched` or `queued`.
- **O2.** A receipt names only attempts that this call's own locked write put on
  the record. When another writer replaces the attempt before the reply is built,
  the receipt still names this call's attempt, and a call whose write was dropped
  gets `null` and `dispatched: false`.
- **O3.** `cfactory_run_card` lists the stages it queued as well as the one it
  dispatched, also when the first stage fails or is refused after the queue write.
- **O4.** `cfactory_create_card`, `cfactory_update_card` and `cfactory_move_card`
  reply `dispatch_receipt` beside the card fields: a list when the write's intake
  dispatched, `null` otherwise. The stored card, card reads and the hub `Card`
  contract do not change.
- **O5.** An item addresses exactly one attempt in `cfactory_stop_card_stage`: its
  `stage`, `run_id` and `repository_id` with the card key, and its `revision` as
  `expected_revision`. With it a queued attempt is stopped, a dispatched code
  attempt is stopped or its stop accepted, and no other attempt changes. Whether
  the upstream can cancel stays the stop tool's answer.
- **O6.** The tool descriptions and `docs/guides/planning-board.md` describe the
  receipt, its `null` case and how to use it with the stop tool.
- **O7.** The deployed MCP returns `dispatch_receipt` from `cfactory_code_card`.

## Affected users and systems

- RFactory #22: the only known consumer. It has no receipt code yet, so the field
  names here become its contract.
- CFactory backend: `card_intake.py`, `card_ops.py`, `mcp.py`, `routes_cards.py`.
- Every MCP and REST caller of the stage actions sees one new reply key.
- The cockpit ignores unknown keys; no frontend change.

## Constraints

- Additive only: no existing reply key changes or disappears, except that the
  loser of a same-attempt dispatch race now gets `dispatched: false` (O2).
- No migration and no new stored field: `stage_runs` already holds `run_id` and
  `revision`.
- The `Card` model stays as the hub contract has it
  (`planning-card-conformance.yml`).
- A receipt must not reveal more than the reply's card already does: a non-null
  receipt is returned only after the card was read again and passed the
  viewer-role check, also on a refusal; `authorized_project_id` is not in it.
- No new write to an upstream, and no change to the human-in-the-loop gates.
- The per-file ruff and `mypy --strict` ratchet must not regress on the touched
  files.

## Open questions

None blocking. The answers taken are in the spec:

- A failed dispatch is not in the receipt (the stop tool treats it as terminal).
- REST `POST` and `PATCH /api/cards` keep returning the bare `Card`; only the MCP
  card writes add the key in this slice.

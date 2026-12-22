---
status: approved
issue: 627
author: olafkfreund
---

# Intent: card PATCH resolves its target before taking the card lock

## Problem

`card_ops.update_card` passes `_prepare_card_patch` as the `prepare` hook of `CardStore.update`, which runs it inside the transaction that holds the card's row lock. On a retarget or a sync, `_prepare_card_patch` calls `store.project_id_for_card_create` and `store.git_target_for_card` (repository, connection and credential lookups), and each opens a second pooled DB connection while the first still holds the lock. Under many concurrent PATCHes the pool can run dry with every holder waiting on a second connection. Item 2 of #627; item 1 shipped in #632.

## Proposed outcome

- **O1.** In the normal case (the card did not change between read and write), a card PATCH makes no `project_id_for_card_create` or `git_target_for_card` call while the card lock is held.
- **O2.** When the card changes between the read and the write, the PATCH still gives the same result as today (no lost update, same checks against the current card).
- **O3.** Authorization, target-lock and issue-state rules and their error responses are unchanged.

## Affected users and systems

CFactory backend: REST `PATCH /api/cards/{key}` and the MCP `cfactory_update_card` tool (both through `card_ops.update_card`).

## Constraints

No schema change. No change to `_card_write_check`/`_git_target_check` (the grants write check) in this issue. The "banned constructs" gate applies (no `str(exc)` in HTTP details).

## Open questions

None.

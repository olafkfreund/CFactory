---
status: approved
issue: 627
intent: intent/2026-12-11-627-decrypt-outside-card-lock.md
---

# Spec: card PATCH resolves its target before taking the card lock

## Design

Optimistic first attempt, today's locked path as the fallback, in `card_ops.update_card` (`apps/backend/cfactory/card_ops.py`, about lines 464-505):

1. Read the card without a lock: `current = store.get(card_key)`. If `None`, raise `CardNotFoundError` as today.
2. On a copy of the fields, run `_prepare_card_patch(store, current, attempt_fields, access, allow_issue_adoption)` outside any transaction. Its exceptions propagate unchanged.
3. Write with `store.update(card_key, attempt_fields, expected=current)` and no `prepare`. `update` already locks the row and returns `None` when `updated_at` (or tenant) differs from the snapshot (`_snapshot_matches`), so the write happens only if the card is exactly the one the checks saw.
4. If that returns `None`, run today's code unchanged: `store.update(card_key, fields, prepare=prepare)` with the original fields, where `prepare` runs `_prepare_card_patch` under the lock. That handles both "changed meanwhile" and "deleted meanwhile" exactly as today.

The rest of `update_card` (audit record, intake, role check) is unchanged and uses the `sync` value of whichever attempt wrote.

## Alternatives rejected

- Pass precomputed results into `prepare` and re-check fields under the lock: needs to know which card fields each lookup depends on; the `updated_at` snapshot already covers every card field.
- Retry the optimistic attempt in a loop: one fallback to the current locked path is bounded and keeps today's behaviour under contention.
- Avoid the lookups entirely (an authorization check without a `GitTarget`): a larger change to `_authorized_target`.

## Risks

- Under contention a PATCH does the lookups twice (once optimistic, once locked); the locked path is today's cost.
- Repository and connection rows were never locked by the card lock, so moving the lookups before it loses no guarantee.
- `_adopt_pending_issue` runs in the optimistic attempt; it must not write. Verify it only reads and mutates `fields`; if it writes, keep adoption on the locked path only (record as a deviation).

## Verification

- O1: test that wraps `store.update` to set a flag while it runs and wraps `project_id_for_card_create` / `git_target_for_card` to record the flag; a retarget PATCH and a grants-mode sync PATCH record only "not in update".
- O2: test that changes the card (bumps `updated_at`) between the unlocked read and the write; the PATCH still applies against the current card and the fallback ran.
- O3: the existing `tests/test_cards_api.py`, `tests/test_card_access.py`, `tests/test_git_multi_connection.py` and `tests/test_store_concurrency.py` pass unchanged, including `test_patch_checks_issue_ref_after_acquiring_card_lock`.

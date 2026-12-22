---
status: approved
issue: 627
spec: spec/2026-12-11-627-decrypt-outside-card-lock.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages; Codex has no shell this session
tiers:
  1: "heavy — concurrency and authorization path of card writes"
reviewers:
  - agy (plan) # agent-team: the step is heavy; Codex, the default plan reviewer, cannot run shell commands this session
  - claude (diff) # a provider other than the implementer (agy)
files:
  - apps/backend/cfactory/card_ops.py
  - tests/test_card_access.py
  - tests/test_cards_api.py
  - plan/2026-12-11-627-decrypt-outside-card-lock.md
dependencies: []
---

# Plan: card PATCH resolves its target before taking the card lock

CFactory, branch `fix/627-decrypt-outside-card-lock` off `dev`. Item 2 of #627; item 1 shipped in #632, so the PR says `Closes #627`.

## Decisions carried from the spec

- In `update_card` (`apps/backend/cfactory/card_ops.py`, about lines 464-505), after `store = _checked_git(store, access)`:
  - `current = store.get(card_key)`; `None` → `raise CardNotFoundError(card_key)`.
  - `attempt = dict(fields)`; `sync = _prepare_card_patch(store, current, attempt, access, allow_issue_adoption)`.
  - `updated = store.update(card_key, attempt, expected=current)`.
  - If `updated is None`: today's code unchanged, `updated = store.update(card_key, fields, prepare=prepare)` with the existing `prepare` closure (which resets `sync`), then `None` → `CardNotFoundError`.
  - The rest of the function is unchanged; the final `if` reads `fields`: change it to read the fields of the attempt that wrote (`attempt` or `fields`), since `_prepare_card_patch` adds `issue_state_wanted` to the dict it is given.
- Before coding, read `_adopt_pending_issue` (`card_ops.py`, about line 552). If it writes to the database or calls out, skip the optimistic attempt when `current.issue_create_attempt` is set (go straight to the locked path) and record that under Deviations.
- `store.get` honours the tenant scope like `update`; check that `_checked_git`'s wrapped store exposes `get` with the same scope (it is a view of the same store).
- One-line comment above the optimistic attempt: `# #627: target lookups open their own connections; run them before the card lock, fall back to the locked path if the card moved.`

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No target lookups while the card lock is held, in the normal case | new test test_patch_resolves_target_before_card_lock (retarget and grants sync cases) | pre-merge |
| O2 A card changed between read and write still patches correctly | new test test_patch_falls_back_to_locked_path_when_card_moved | pre-merge |
| O3 Authorization and lock rules unchanged | existing tests in tests/test_cards_api.py, tests/test_card_access.py, tests/test_git_multi_connection.py, tests/test_store_concurrency.py | pre-merge |

## Steps

1. Apply the decisions. Tests, reusing the helpers in `tests/test_card_access.py` (`board`, `_person`, grants-mode fixtures) and `tests/test_cards_api.py`:
   - `test_patch_resolves_target_before_card_lock`: monkeypatch the store class's `update` to set a flag for its duration, and `project_id_for_card_create` and `git_target_for_card` to append the flag to a list; PATCH a card's `repository_id` (retarget) and, in grants mode, PATCH a status that syncs; assert the recorded list is non-empty, that both lookups fired at least once across the two PATCHes, and that every recorded flag is `False`.
   - `test_patch_falls_back_to_locked_path_when_card_moved`: monkeypatch `CardStore.update` on the class (grants mode copies the store with `copy.copy`) with a one-shot wrapper that, when `expected is not None`, first makes a concurrent edit to the same card through the real `update` (e.g. its title), then calls the real `update`; assert the returned card carries both the concurrent edit and the PATCH edit, and that a later `update` call received `prepare`. Do not freeze `_now` (the snapshot compares `updated_at`).
   → verify by:
   ```bash
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest tests/test_card_access.py tests/test_cards_api.py tests/test_git_multi_connection.py tests/test_store_concurrency.py tests/test_mcp.py -q
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff check apps/backend/cfactory/card_ops.py tests/test_card_access.py tests/test_cards_api.py
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff format --check apps/backend/cfactory/card_ops.py tests/test_card_access.py tests/test_cards_api.py
   git add -N apps/backend/cfactory/card_ops.py && /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/python scripts/ratchet_lint.py --tool mypy --base origin/dev --package apps/backend --package scripts
   ```
   (The ratchet only gates committed files; the manager reruns it after committing.)
   Red run: `test_patch_resolves_target_before_card_lock` before the change fails (lookups record `True`).
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; use `/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin` (no venv in the worktree).
   - Keep `_card_write_check` / `_git_target_check` untouched; they still run under the lock inside `update`.
   - HTTP details stay literal strings (banned-constructs gate).
   - `tests/test_card_lifecycle_model.py` needs `factory_cli`, which the local venv lacks; it is not in the command above.

## Post-merge

None.

## Tests

The commands under step 1, all green.

## Rollback

Revert the merge commit.

## Deviations

- Step 1: the `# #627` comment is wrapped over two lines (same words) to stay within the 100-character line limit.

## Evidence

- 1: `PYTHONPATH=apps/backend pytest tests/test_card_access.py tests/test_cards_api.py tests/test_git_multi_connection.py tests/test_store_concurrency.py tests/test_mcp.py -q` → 166 passed; ruff check and format --check → clean; `mypy --strict apps/backend/cfactory/card_ops.py` → no issues
- 1 red: `PYTHONPATH=apps/backend pytest tests/test_card_access.py tests/test_cards_api.py -q -k "before_card_lock or card_moved"` (before the change) → 2 failed: lookups ran under the lock (assert all(held is False ...)); concurrent title lost ('original' == 'concurrent')
- O1: `pytest tests/test_card_access.py -q -k before_card_lock` → passed
- O2: `pytest tests/test_cards_api.py -q -k card_moved` → passed
- O3: `pytest tests/test_card_access.py tests/test_cards_api.py tests/test_git_multi_connection.py tests/test_store_concurrency.py tests/test_mcp.py -q` → 166 passed

## Review triage

- claude-diff r1: 3 findings
- claude-diff r1 F1 the fallback test runs only in tenant mode => rejected: grants checks under the lock are unchanged code, covered by the existing grants tests
- claude-diff r1 F2 the fallback still looks up targets under the lock when writes collide => rejected: by design in the spec (normal case only); stated in the PR
- claude-diff r1 F3 a failure on the unlocked read is not retried under the lock => rejected: the result equals the caller's PATCH landing just before the concurrent change
- agy-plan r1: 4 findings
- agy-plan r1 F1 the lock test passes vacuously if no lookup fires => fixed (plan: assert non-empty and both lookups fired)
- agy-plan r1 F2 patching store.get also fires on later reads; grants mode copies the store => fixed (plan: one-shot class-level update wrapper)
- agy-plan r1 F3 verify misses the mypy ratchet => fixed (plan: ratchet_lint --tool mypy)
- agy-plan r1 F4 updated_at is wall-clock => rejected: existing snapshot contract used by every locked write; the test must not freeze _now (in plan)

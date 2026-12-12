---
status: draft
issue: 646
spec: spec/2026-12-12-646-stuck-issue-create-attempt.md
tiers:
  1: "standard — a one-line MCP change plus its tests; reverses a tested refusal, covered by exact assertions"
  2: "standard — about 20 lines of new logic in the card patch path with regression tests on both surfaces"
  3: "light — two documentation sentences and one schema description"
reviewers:
  - claude (plan) # batch 2026-12-12d: the manager session reviews the plan; steps 1 and 2 are not light
  - claude (diff) # batch 2026-12-12d: the manager session reviews the diff
files:
  - intent/2026-12-12-646-stuck-issue-create-attempt.md
  - spec/2026-12-12-646-stuck-issue-create-attempt.md
  - plan/2026-12-12-646-stuck-issue-create-attempt.md
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/card_ops.py
  - tests/test_status_writeback.py
  - docs/guides/github-card-sync.md
dependencies: []
---

# Plan: a card with a stuck issue-create attempt can always be released

CFactory, branch `fix/646-stuck-issue-create-attempt` off `origin/dev`, worktree `cf646`. The team lead for this issue implements all steps in one session (they are sequential), so there is no `coders:` entry. The PR targets `dev` and says `Closes #646`: nothing is post-merge.

## Decisions carried from the spec

- **Problem.** A lost answer leaves `issue_create_attempt` set. Recovery never runs for GitLab, with sync off, or with the pinned target deleted, so the card stays `target_locked`. REST `PATCH issue_ref` adopts; MCP is refused; with the pinned target deleted even REST is refused.
- **Option 1 (expiry) is rejected.** With sync off, expiry lets a later sync post a second issue although a recovery at that time would have found the first. On GitLab it turns a lost answer into a certain duplicate. It also needs a bound and a clock. Nothing in this plan clears an attempt without an explicit write.
- **D1 MCP adoption.** `_tool_update_card` in `apps/backend/cfactory/mcp.py` (about line 1494) passes `allow_issue_adoption=True` to `card_ops.update_card`. The adoption rule itself does not change.
- **D2 Release when the pinned target is gone.** In `_prepare_card_patch` (`apps/backend/cfactory/card_ops.py`, about line 590), before the adoption branch: for `card.issue_create_attempt and retargeting`, call a new read-only helper `_pinned_target_gone(store, card) -> bool`. It returns True when `IssueCreateTarget.model_validate_json(card.issue_create_target or "")` fails, or when `store.scoped(card.tenant_id).git_target_for_issue_create(card, pinned)` raises `GitResourceNotFoundError`; any other outcome, including `GitConfigError`, is False. When True: `fields.update(issue_create_attempt=None, issue_create_target=None, issue_create_started_at=None, github_sync_error=None)` and the write continues through the existing ordinary-retarget branch (`elif retargeting:` with its project access check). The later `not card.issue_create_attempt` test (about line 609) treats a released card as having no attempt. No `allow_issue_adoption` is needed for a release.
- **D3 Still refused.** While the pinned target exists: another `repository_id`, or an issue outside the pinned project, is `target_locked`. A pinned target that exists but no longer matches (`GitConfigError`) is `target_locked`.
- **D4.** Recovery needs the pinned repository or connection row; once deleted it never resolves, so a release cannot hide an issue a later recovery would have found.
- **D5 Docs.** The guide section "When opening an issue loses its answer" and the MCP `issue_ref` description.
- **Not done:** expiry, a new MCP tool, release on `GitConfigError`, a UI change, a schema change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 An MCP client can settle a pending attempt by setting issue_ref under the REST rule | test_mcp_update_adopts_pending_issue_and_clears_attempt in tests/test_status_writeback.py; red before step 1 | pre-merge |
| O2 When the pinned target no longer exists, an explicit issue_ref or repository_id change releases the attempt | test_retarget_releases_attempt_when_pinned_repository_is_deleted (REST and MCP cases) in tests/test_status_writeback.py; red before step 2 | pre-merge |
| O3 Nothing clears an attempt on its own and other refusals stay | test_attempt_survives_sync_when_recovery_is_impossible and the target_locked assertions in tests/test_status_writeback.py | pre-merge |
| O4 The guide says how to release a stuck card on both surfaces | docs/guides/github-card-sync.md, read in the diff review | pre-merge |

## Steps

1. **MCP adoption (D1).** Tests first, in `tests/test_status_writeback.py`:
   - In `test_rest_patch_adopts_pending_issue_and_clears_attempt` (about line 594), change the MCP call's `issue_ref` to an issue outside the pinned project (`"acme/other#9"`); it must still answer `target_locked` and leave the attempt unchanged.
   - Add `test_mcp_update_adopts_pending_issue_and_clears_attempt(board: Board) -> None`: same setup (GitHub connection, repository `acme/recovery`, a sync that answers 504 leaves the attempt set), then `tools/call cfactory_update_card` with `issue_ref="acme/recovery#9"`. Assert the response has no `target_locked`, the card's `issue_ref` is `acme/recovery#9`, and `_create_attempt(store, card) == (None, None, None)`.
   - Run it and record the red result (the new test fails with `target_locked`), then make the change in `mcp.py`.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/cf646 || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_status_writeback.py tests/test_mcp.py
   ```
   Deps: none

2. **Release when the pinned target is gone (D2, D3).** Tests first, in the same file:
   - `test_retarget_releases_attempt_when_pinned_repository_is_deleted`, parametrized over the surface (`rest`, `mcp`): two repositories on one GitHub connection; a card on the first; a 504 sync leaves the attempt; before the delete, a write with the second `repository_id` is `target_locked`; `store.delete_repository(first.id)`; the same write now succeeds, the card has the second `repository_id`, and `_create_attempt` is `(None, None, None)`.
   - A case in the same test or a second one: after the delete, setting only `issue_ref` (an issue in the second repository's project, with `repository_id` set to it) also releases.
   - `test_attempt_survives_sync_when_recovery_is_impossible`, parametrized over `gitlab` and `sync-off`: after a lost answer and past the recovery grace (set `issue_create_started_at` back as the existing recovery tests do), three `sync_card` calls leave `_create_attempt` unchanged and send no further POST. Green before and after.
   - A pinned target that exists but no longer matches (edit the repository's `project`): a retargeting write is still `target_locked`.
   - Run and record the red result (the release test fails with `target_locked` on both surfaces), then add `_pinned_target_gone` and the release branch.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/cf646 || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp.py
   ```
   Deps: 1

3. **Docs (D5).** `docs/guides/github-card-sync.md` (about lines 97 to 99): after "Resolve it by setting the card's `issue_ref` to the right issue", say this works over `PATCH` and over `cfactory_update_card`, and add: when the card's repository or connection has been deleted, setting `repository_id` or `issue_ref` releases the card. In `mcp.py`, add one sentence to the `issue_ref` description in `_CARD_FIELDS`: it also settles a pending issue-create attempt when the issue is in the card's repository.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/cf646 || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   ```
   Deps: 2

Traps (all steps):
- **Overlap with #644 (team tf1788):** it changes `card_ops.py` in the same area (`update_card` and `_prepare_card_patch`, the description refusal). Keep the D2 edit to the adoption branch and one new helper. If #644 merges first, merge `origin/dev` into this branch and re-run step 2's checks; expect a textual conflict near line 590.
- `_prepare_card_patch` runs twice per write since #627 (once before the card lock, once under it), so `_pinned_target_gone` must only read.
- `update_card` returns early when `issue_create_attempt` is among the written fields (about line 557), so a release or adoption does not sync in the same write. Keep that; assert the stored fields, not a sync result.
- Deleting a repository does not touch cards: the card keeps the stale `repository_id`, which is why the lock cannot be left today.
- Under grants access the store is the checked one (`_checked_git`); `git_target_for_issue_create` raises not-found before its access check. `tests/test_card_access.py` must stay green.
- `GitConfigError` is a `ValueError`; parse the pinned target in its own `try` so a changed target is not taken for an unreadable one.
- Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
- New test functions need `-> None` and typed arguments (mypy strict in the ratchet).
- Commit with `--no-verify`.

## Post-merge

None.

## Tests

Step 3's two commands: the whole suite passes and the ratchet says PASSED. Red runs: step 1's new MCP test and step 2's release test fail with `target_locked` before their code change.

## Rollback

Revert the merge commit. No schema or data change.

## Deviations

None yet.

## Evidence

## Review triage

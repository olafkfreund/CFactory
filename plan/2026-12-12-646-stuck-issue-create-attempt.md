---
status: draft
issue: 646
spec: spec/2026-12-12-646-stuck-issue-create-attempt.md
tiers:
  1: "standard — about 20 lines of new logic in the card patch path with regression tests on both surfaces"
  2: "light — two documentation sentences and one schema description, checked by the suite and the ratchet"
reviewers:
  - claude (plan) # batch 2026-12-12d: the manager session reviews the plan; step 1 is not light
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

CFactory, branch `fix/646-stuck-issue-create-attempt` off `origin/dev`, worktree `cf646`. The team lead for this issue implements both steps in one session (they are sequential), so there is no `coders:` entry. The PR targets `dev` and says `Refs #646`: MCP adoption is deferred to an owner decision, so the issue stays open.

## Decisions carried from the spec

- **Problem.** A lost answer leaves `issue_create_attempt` set. Recovery never runs for GitLab, with sync off, or with the pinned target deleted, so the card stays `target_locked`. REST `PATCH issue_ref` adopts; MCP is refused on purpose; with the pinned target deleted even REST is refused, so nothing can release the card.
- **Option 1 (expiry) is rejected.** With sync off, expiry lets a later sync post a second issue although a recovery at that time would have found the first. On GitLab it turns a lost answer into a certain duplicate. It also needs a bound and a clock. Nothing in this plan clears an attempt without an explicit write.
- **D1 Adoption is unchanged.** REST adopts under today's rule; MCP `cfactory_update_card` stays refused with `target_locked` while the pinned target exists. `mcp.py`'s handler is not changed.
- **D2 Release when the pinned target is gone.** In `_prepare_card_patch` (`apps/backend/cfactory/card_ops.py`, about line 590), before the adoption branch: for `card.issue_create_attempt and retargeting`, call a new read-only helper `_pinned_target_gone(store, card) -> bool`. It returns True when `IssueCreateTarget.model_validate_json(card.issue_create_target or "")` fails, or when `store.scoped(card.tenant_id).git_target_for_issue_create(card, pinned)` raises `GitResourceNotFoundError`; any other outcome, including `GitConfigError`, is False. When True: `fields.update(issue_create_attempt=None, issue_create_target=None, issue_create_started_at=None, github_sync_error=None)` and the write continues through the existing ordinary-retarget branch (`elif retargeting:` with its project access check). The later `not card.issue_create_attempt` test (about line 609) treats a released card as having no attempt. No `allow_issue_adoption` is needed for a release.
- **D3 Still refused.** While the pinned target exists: another `repository_id`, or an issue outside the pinned project, is `target_locked`. A pinned target that exists but no longer matches (`GitConfigError`) is `target_locked`.
- **D4.** Recovery needs the pinned repository or connection row; once deleted it never resolves, so a release cannot hide an issue a later recovery would have found.
- **D5 Docs.** The guide section "When opening an issue loses its answer" and the MCP `issue_ref` description, both describing today's behaviour: MCP cannot adopt.
- **Not done:** expiry, MCP adoption, a new MCP tool, release on `GitConfigError`, a UI change, a schema change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 When the pinned target no longer exists, an explicit issue_ref or repository_id change releases the attempt | test_retarget_releases_attempt_when_pinned_repository_is_deleted (REST and MCP cases) in tests/test_status_writeback.py; red before the step 1 code | pre-merge |
| O2 Nothing clears an attempt on its own and other refusals stay | test_attempt_survives_sync_when_recovery_is_impossible, the target_locked assertions and the unchanged test_rest_patch_adopts_pending_issue_and_clears_attempt in tests/test_status_writeback.py | pre-merge |
| O3 The guide and the MCP schema say what releases a stuck card on each surface | docs/guides/github-card-sync.md and the issue_ref description in apps/backend/cfactory/mcp.py, read in the diff review | pre-merge |

## Steps

1. **Release when the pinned target is gone (D2, D3).** Tests first, in `tests/test_status_writeback.py`:
   - `test_retarget_releases_attempt_when_pinned_repository_is_deleted`, parametrized over the surface (`rest`, `mcp`): two repositories on one GitHub connection; a card on the first; a 504 sync leaves the attempt; before the delete, a write with the second `repository_id` is `target_locked`; `store.delete_repository(first.id)`; the same write now succeeds, the card has the second `repository_id`, and `_create_attempt` is `(None, None, None)`.
   - A case in the same test or a second one: after the delete, setting only `issue_ref` (an issue in the second repository's project, with `repository_id` set to it) also releases.
   - `test_attempt_survives_sync_when_recovery_is_impossible`, parametrized over `gitlab` and `sync-off`: after a lost answer and past the recovery grace (set `issue_create_started_at` back as the existing recovery tests do), three `sync_card` calls leave `_create_attempt` unchanged and send no further POST. Green before and after.
   - `test_rest_patch_adopts_pending_issue_and_clears_attempt` is not touched and must stay green: MCP adoption is still refused.
   - A pinned target that exists but no longer matches (edit the repository's `project`): a retargeting write is still `target_locked`.
   - Run and record the red result (the release test fails with `target_locked` on both surfaces), then add `_pinned_target_gone` and the release branch.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/cf646 || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp.py
   ```
   Deps: none

2. **Docs (D5).** `docs/guides/github-card-sync.md` (about lines 97 to 99): after "Resolve it by setting the card's `issue_ref` to the right issue", say this works over the REST `PATCH` only (the MCP tools answer `target_locked`), and add: when the card's repository or connection has been deleted, setting `repository_id` or `issue_ref`, over REST or MCP, releases the card. In `mcp.py`, add one sentence to the `issue_ref` description in `_CARD_FIELDS`: while an issue-create attempt is pending, this tool cannot adopt an issue (`target_locked`); use the REST `PATCH`.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/923992629301/scratchpad/wt/cf646 || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   ```
   Deps: 1

Traps (all steps):
- **Overlap with #644 (team tf1788):** it changes `card_ops.py` in the same area (`update_card` and `_prepare_card_patch`, the description refusal). Keep the D2 edit to the adoption branch and one new helper. If #644 merges first, merge `origin/dev` into this branch and re-run step 1's checks; expect a textual conflict near line 590.
- `_prepare_card_patch` runs twice per write since #627 (once before the card lock, once under it), so `_pinned_target_gone` must only read.
- `update_card` returns early when `issue_create_attempt` is among the written fields (about line 557), so a release or adoption does not sync in the same write. Keep that; assert the stored fields, not a sync result.
- Deleting a repository does not touch cards: the card keeps the stale `repository_id`, which is why the lock cannot be left today.
- Under grants access the store is the checked one (`_checked_git`); `git_target_for_issue_create` raises not-found before its access check. `tests/test_card_access.py` must stay green.
- `GitConfigError` is a `ValueError`; parse the pinned target in its own `try` so a changed target is not taken for an unreadable one.
- Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
- New test functions need `-> None` and typed arguments (mypy strict in the ratchet).
- Commit with `--no-verify`.

## Not in this task

- **Open owner question: may an MCP client adopt a pending issue by setting `issue_ref`?** MCP is refused on purpose (#574, PR #629, with a test). The change would be one argument in `_tool_update_card`. The manager has put it on the owner list and on #646. Until it is answered, a GitLab or sync-off card with a stuck attempt is released over REST only.

## Post-merge

None.

## Tests

Step 2's two commands: the whole suite passes and the ratchet says PASSED. Red run: step 1's release test fails with `target_locked` on both surfaces before the code change.

## Rollback

Revert the merge commit. No schema or data change.

## Deviations

None yet.

## Evidence

## Review triage

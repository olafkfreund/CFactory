---
status: approved
issue: 646
intent: intent/2026-12-12-646-stuck-issue-create-attempt.md
---

# Spec: a card with a stuck issue-create attempt can always be released

## The two options

**Option 1: expire a stale attempt when recovery is impossible.** Rejected.

- *Sync turned off:* recovery is impossible only for now. Expiry clears the attempt; when sync is turned on again the card posts a new issue, although a recovery at that moment would have found the first one. That is exactly the duplicate the constraint forbids.
- *GitLab:* recovery is impossible because the search is not implemented. Expiry would post again after the bound, so a lost answer on GitLab becomes a certain duplicate where today it is a locked card and a message.
- *Deleted target:* expiry is safe there, but it is the one case where nothing happens anyway (no target, no post).
- It also needs a bound, a clock in the sync path, and a decision on who is told. More code, and wrong in two of three cases.

**Option 2: an explicit release.** Chosen. A person or an agent who has looked at the tracker names the issue, or moves the card. Nothing is cleared without that write, so no sync can post a duplicate on its own. It is also the smaller change.

One part of option 2 is not in this task: MCP writes on a locked card, that is adopting a pending issue by setting `issue_ref` and releasing a card whose pinned target was deleted. MCP is refused on purpose today (#574, with a test), and whether agents may adopt is the owner's decision. It is an open owner question on #646.

## Design

- **D1 Adoption is unchanged.** REST `PATCH issue_ref` adopts under today's rule; MCP `cfactory_update_card` is still refused with `target_locked`, whether the pinned target exists or not.
- **D2 Release when the pinned target is gone.** In `_prepare_card_patch` (`apps/backend/cfactory/card_ops.py`), for a card with a pending attempt and a retargeting write: if the pinned target cannot be read or its repository or connection no longer exists (`store.git_target_for_issue_create` raises `GitResourceNotFoundError`, or `issue_create_target` does not parse), the attempt is released: `issue_create_attempt`, `issue_create_target` and `issue_create_started_at` are set to `None` and `github_sync_error` to `None` in the same write, and the write goes on as an ordinary retarget (the existing branch with its project access check). This applies over REST only: the release requires `allow_issue_adoption`, which only the REST route passes. Over MCP the write is `target_locked` as today.
- **D3 What stays refused.** While the pinned target exists: a write that changes `repository_id`, or names an issue outside the pinned project, is `target_locked` as today. A pinned target that exists but no longer matches (`GitConfigError`, "issue create target changed") is also still `target_locked`: the repository can be changed back, and then recovery works.
- **D4 Why D2 cannot cause a duplicate that recovery would have prevented.** Recovery needs `git_target_for_issue_create` to resolve the pinned repository or connection by id. Once that row is deleted it never resolves again, so no later sync could have found the first issue. The release needs an explicit write by someone the card has been telling "possible duplicate: check the issue tracker".
- **D5 Docs.** `docs/guides/github-card-sync.md`, "When opening an issue loses its answer": say that adopting by `issue_ref` works over REST `PATCH` only, and that when the card's repository or connection was deleted, setting `repository_id` or `issue_ref` over REST `PATCH` releases the card. The `issue_ref` description in the MCP schema gets one sentence describing today's behaviour: while an issue-create attempt is pending, MCP cannot change `issue_ref` or `repository_id`; use the REST `PATCH`.
- **D6 Tests**, in `tests/test_status_writeback.py`:
  - `test_rest_patch_adopts_pending_issue_and_clears_attempt` is not changed: it keeps asserting that MCP adoption is refused.
  - New: pinned repository deleted, then REST `PATCH` with a new `repository_id` releases the attempt, and so does a REST `PATCH` with `issue_ref`; before the delete both are `target_locked`; after the delete the same write over MCP is still `target_locked` and leaves the attempt unchanged.
  - New: with a GitLab target and with sync turned off, the attempt stays after any number of syncs (no expiry).

## Alternatives rejected

- Option 1, above.
- A separate MCP tool `cfactory_clear_issue_create`: it raises the same owner question as MCP adoption.
- Releasing on `GitConfigError` too: the target can be changed back, so a later recovery could still find the issue.
- A UI button: the cockpit already uses the REST `PATCH`; no UI change is needed for this.

## Risks

- D2: if a deleted repository is added again and the card is pointed at it, a new issue is opened there although one may exist. The card has said "possible duplicate" until then.
- Every stuck card can be released only over REST until the owner question is answered.
- #644 changes the same function.

## Verification

- O1: the deleted-target REST tests; red before D2.
- O2: the no-expiry tests (green before and after) and the still-refused cases, including the MCP refusals before and after the delete.
- O3: the guide and schema text, checked by reading; `mkdocs build --strict` if the docs build is available.

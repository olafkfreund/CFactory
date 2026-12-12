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

**Option 2: an explicit release.** Chosen. A person or an agent who has looked at the tracker names the issue, or moves the card. Nothing is cleared without that write, so no sync can post a duplicate on its own. It is also the smaller change: the rule exists already for REST.

## Design

- **D1 MCP adoption.** `_tool_update_card` (`apps/backend/cfactory/mcp.py`) passes `allow_issue_adoption=True` to `card_ops.update_card`, as the REST route does. The rule in `_prepare_card_patch` and `_adopt_pending_issue` is unchanged: the repository must stay the same, the issue must be in the pinned project, the pinned target must resolve; the attempt fields and the sync error are cleared in the same write. `cfactory_move_card` and `cfactory_reprioritise_card` share the handler but their schemas carry no `issue_ref`, so nothing changes for them.
- **D2 Release when the pinned target is gone.** In `_prepare_card_patch` (`apps/backend/cfactory/card_ops.py`), for a card with a pending attempt and a retargeting write: if the pinned target cannot be read or its repository or connection no longer exists (`store.git_target_for_issue_create` raises `GitResourceNotFoundError`, or `issue_create_target` does not parse), the attempt is released: `issue_create_attempt`, `issue_create_target` and `issue_create_started_at` are set to `None` and `github_sync_error` to `None` in the same write, and the write goes on as an ordinary retarget (the existing branch with its project access check). This applies on both surfaces and does not need `allow_issue_adoption`.
- **D3 What stays refused.** While the pinned target exists: a write that changes `repository_id`, or names an issue outside the pinned project, is `target_locked` as today. A pinned target that exists but no longer matches (`GitConfigError`, "issue create target changed") is also still `target_locked`: the repository can be changed back, and then recovery works.
- **D4 Why D2 cannot cause a duplicate that recovery would have prevented.** Recovery needs `git_target_for_issue_create` to resolve the pinned repository or connection by id. Once that row is deleted it never resolves again, so no later sync could have found the first issue. The release needs an explicit write by someone the card has been telling "possible duplicate: check the issue tracker".
- **D5 Docs.** `docs/guides/github-card-sync.md`, "When opening an issue loses its answer": say that `issue_ref` can be set over `PATCH` or `cfactory_update_card`, and that when the card's repository was deleted, setting `repository_id` or `issue_ref` releases the card. The `issue_ref` description in the MCP schema gets one sentence on settling a pending attempt.
- **D6 Tests**, in `tests/test_status_writeback.py`:
  - `test_rest_patch_adopts_pending_issue_and_clears_attempt` asserts today that MCP is refused. That assertion is replaced: the MCP call with another repository's issue is still `target_locked`, and a new test adopts over MCP and checks the attempt is cleared and `issue_ref` set.
  - New: pinned repository deleted, then REST `PATCH` with a new `repository_id` releases the attempt; the same over MCP with `issue_ref`; and without the delete both are still `target_locked`.
  - New: with a GitLab target and with sync turned off, the attempt stays after any number of syncs (no expiry), and adoption over MCP releases it.

## Alternatives rejected

- Option 1, above.
- A separate MCP tool `cfactory_clear_issue_create`: a second way to do what `issue_ref` on `cfactory_update_card` already offers in its schema.
- Releasing on `GitConfigError` too: the target can be changed back, so a later recovery could still find the issue.
- A UI button: the cockpit already uses the REST `PATCH`; no UI change is needed for this.

## Risks

- D1 reverses a tested decision from #574 (PR #629): MCP adoption was refused on purpose. The rule is the same as REST, and MCP callers already hold the write scope; the reviewer should confirm the owner accepts agents adopting.
- D2: if a deleted repository is added again and the card is pointed at it, a new issue is opened there although one may exist. The card has said "possible duplicate" until then.
- #644 changes the same function.

## Verification

- O1: the MCP adoption test; red before D1.
- O2: the deleted-target tests on both surfaces; red before D2.
- O3: the no-expiry tests (green before and after) and the still-refused cases.
- O4: the guide text, checked by reading; `mkdocs build --strict` if the docs build is available.

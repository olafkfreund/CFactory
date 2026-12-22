---
status: approved
issue: 646
intent: intent/2026-12-12-646-stuck-issue-create-attempt.md
---

# Spec: a card whose pinned issue target was deleted can be released

## The two options

**Option 1: expire a stale attempt when recovery is impossible.** Rejected.

- *Sync turned off:* recovery is impossible only for now. Expiry clears the attempt; when sync is turned on again the card posts a new issue, although a recovery at that moment would have found the first one. That is exactly the duplicate the constraint forbids.
- *GitLab:* recovery is impossible because the search is not implemented. Expiry would post again after the bound, so a lost answer on GitLab becomes a certain duplicate where today it is a locked card and a message.
- *Deleted target:* expiry is safe there, but it is the one case where nothing happens anyway (no target, no post).
- It also needs a bound, a clock in the sync path, and a decision on who is told. More code, and wrong in two of three cases.

**Option 2: an explicit release.** Chosen. A person who has looked at the tracker names the issue, or moves the card. Nothing is cleared without that write, so no sync can post a duplicate on its own.

Not in this task: MCP writes on a locked card (adopting a pending issue by setting `issue_ref`, or releasing a card whose pinned target was deleted). MCP is refused on purpose today (#574, with a test), and whether agents may do this is the owner's decision. It is an open owner question on #646.

## Design

All code is in `_prepare_card_patch` (`apps/backend/cfactory/card_ops.py`) and one or two private helpers next to `_adopt_pending_issue`.

- **D1 Adoption is unchanged.** REST `PATCH issue_ref` adopts under today's rule; MCP `cfactory_update_card` is still refused with `target_locked`, whether the pinned target exists or not.
- **D2 When the new path applies.** Only when all hold: the card has a pending attempt; the caller passes `allow_issue_adoption` (REST only); the write sets `repository_id` to another repository (not to `null`, which stays `target_locked`); and the pinned target is gone. A write that changes only `issue_ref` keeps today's path, so with a deleted pinned target it is still `target_locked`: the caller must send `repository_id` too.
- **D3 "Gone".** The pinned target is gone when `issue_create_target` does not parse, or when `store.scoped(card.tenant_id).git_target_for_issue_create(card, pinned)` raises `GitResourceNotFoundError`: the pinned repository row, or the pinned connection row (a pin with `repository_id` null and `connection_id` set), was deleted. Every other outcome is not "gone": a target that resolves, or `GitConfigError` ("issue create target changed"), gives `target_locked` as today; an `HTTPException` from the grants check (403) propagates. This is a behaviour change under grants: a caller who may not see the pinned target now gets 403 where they got 409 `target_locked`, which is right, since grants mode hides that target. The parse and the lookup live in one private helper in `card_ops.py`, shared by `_adopt_pending_issue` and this check.
- **D4 Release or re-pin.** With the pinned target gone, the destination is resolved with the checked store (`store.git_target_for_card(preview)`, so the grants target check runs for the new target) and `IssueCreateTarget.from_target(destination, project)` gives its pin.
  - **Re-pin** when the write does not set `issue_ref`, the old pin parsed, and the destination's work-item `project` (compared without case) and `host_fingerprint` equal the pinned ones: `issue_create_attempt` and `issue_create_started_at` stay, and `issue_create_target` is rewritten to the destination's pin. Recovery searches `pinned.project` on the host for the attempt marker, so it still finds the first issue through the new row. This is the re-added repository case; releasing there would let the card post a second issue in the same project. A re-pin that also changes the card's `description` is refused with `description_conflict`: the coming recovery mirrors the issue body over the card, which would drop the edit (#644).
  - **Release** otherwise (another project or host, a destination without a work-item project, an unreadable old pin, or a write that also names an `issue_ref`): `issue_create_attempt`, `issue_create_target`, `issue_create_started_at` and `github_sync_error` are set to `None` in the same write.
  - Either way the write then goes on as an ordinary retarget, with the existing project access check for the destination.
- **D5 The stored card still shows the attempt.** `_prepare_card_patch` reads `card.issue_create_attempt` in two places (the adoption branch and the grants target check near the end). Both use a local `pending`, false once this write has released or re-pinned, so the write takes the ordinary-retarget branch and the grants check runs for the new target.
- **D6 Why this cannot cause a duplicate that recovery would have prevented.** Recovery needs the pinned repository or connection row by id; once deleted it never resolves. If the card moves to the same project on the same host, the attempt is kept and re-pinned, so recovery runs again and finds the marker. If it moves to another project or host, the first issue is not in the tracker the card now uses. The fingerprint hashes the provider and the connection's base URL. That URL is stripped of blanks and a trailing slash when a connection is saved (`validate_base_url`), and the provider default is filled in, so those spellings compare equal. The host's letter case is not normalised: the same host re-added in another case counts as another host and releases, which could then duplicate. Known and accepted; comparing lower-cased hosts is not possible from the stored hash.
- **D7 Known stuck case, not fixed here.** A pinned target that exists but no longer matches stays `target_locked`: for example a repository whose work-item side used another connection, and that connection was deleted, resolves to a different pin (`GitConfigError`). Detection is not widened in this task; it is CFactory#648.
- **D8 Docs.** `docs/guides/github-card-sync.md`, "When opening an issue loses its answer": adopting by `issue_ref` works over REST `PATCH` only; when the card's repository or connection was deleted, a REST `PATCH` that sets `repository_id` frees the card (and a move to the same project keeps the pending attempt, so the next sync looks for the issue again). The MCP `issue_ref` description gets one sentence: while an issue-create attempt is pending this tool cannot change `issue_ref` or `repository_id`; use the REST `PATCH`.
- **D9 Tests.** In `tests/test_status_writeback.py`: release to another project; re-pin to a re-added repository of the same project, followed by a sync that recovers the first issue with no second POST; a deleted connection pin; `issue_ref` alone refused; `repository_id: null` refused; a re-pin with a changed description refused; `repository_id` with `issue_ref` releases; before the delete `target_locked`; a changed target `target_locked`; MCP refused after the delete; no expiry for GitLab and sync-off. In `tests/test_card_access.py`: a grants-mode release where a member of the destination project succeeds and a non-member gets 403, and the status for a retarget on an existing pinned target: 409 for a caller who may see it, 403 for one who may not. `test_rest_patch_adopts_pending_issue_and_clears_attempt` is not changed.

## Alternatives rejected

- Option 1, above.
- Always release when the pinned target is gone: duplicates the issue when the same repository is added again.
- A separate MCP tool `cfactory_clear_issue_create`: it raises the same owner question as MCP adoption.
- Treating `GitConfigError` as gone: the target can be changed back, so a later recovery could still find the issue.
- A UI button: the cockpit already uses the REST `PATCH`.

## Risks

- Every stuck card can be released only over REST until the owner question is answered; GitLab and sync-off cards only by adoption.
- D7's case stays stuck.
- After a re-pin the card keeps saying "possible duplicate" until the next sync past the recovery grace settles it.
- #644 (PR #647) changes the same function and adds a parse-and-lookup helper for the pinned target.

## Verification

- O1: the release, re-pin, deleted-connection and grants tests; red before the change.
- O2: the no-expiry tests (green before and after) and every still-refused case, including the MCP refusals before and after the delete and `issue_ref` alone.
- O3: the guide and schema text, checked by reading; the suite and the ratchet.

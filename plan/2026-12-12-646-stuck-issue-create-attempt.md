---
status: approved
issue: 646
spec: spec/2026-12-12-646-stuck-issue-create-attempt.md
tiers:
  1: "heavy — the duplicate-issue guard: decides when a pending attempt is cleared or re-pinned, and runs under project grants"
  2: "light — two documentation sentences and one schema description, checked by the suite and the ratchet"
reviewers:
  - claude (plan) # batch 2026-12-12d: the manager session reviews the plan; step 1 is heavy
  - claude (diff) # batch 2026-12-12d: the manager session reviews the diff
files:
  - intent/2026-12-12-646-stuck-issue-create-attempt.md
  - spec/2026-12-12-646-stuck-issue-create-attempt.md
  - plan/2026-12-12-646-stuck-issue-create-attempt.md
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/card_ops.py
  - tests/test_status_writeback.py
  - tests/test_card_access.py
  - docs/guides/github-card-sync.md
dependencies: []
---

# Plan: a card whose pinned issue target was deleted can be released

CFactory, branch `fix/646-stuck-issue-create-attempt` off `origin/dev`, worktree `cf646`. The team lead for this issue implements both steps in one session (they are sequential), so there is no `coders:` entry. The PR targets `dev` and says `Refs #646`: MCP writes on a locked card wait for an owner decision, so the issue stays open.

## Decisions carried from the spec

- **Problem.** A lost answer leaves `issue_create_attempt` set. Recovery never runs for GitLab, with sync off, or with the pinned target deleted, so the card stays `target_locked`. REST `PATCH issue_ref` adopts; MCP is refused on purpose; with the pinned target deleted even REST is refused, so nothing can release the card.
- **Option 1 (expiry) is rejected.** With sync off, expiry lets a later sync post a second issue although a recovery at that time would have found the first. On GitLab it turns a lost answer into a certain duplicate. Nothing in this plan clears an attempt without an explicit write.
- **D1 Adoption is unchanged.** MCP stays refused with `target_locked`, whether the pinned target exists or not. The MCP handler is not changed.
- **D2 When the new path applies.** All of: `card.issue_create_attempt` is set; `allow_issue_adoption` is true (REST only); `fields.get("repository_id")` is not `None` and differs from `card.repository_id` (`repository_id: null` stays `target_locked`); the pinned target is gone. A write that changes only `issue_ref` keeps today's path (`_adopt_pending_issue`), so with a deleted pin it is still `target_locked`.
- **D3 "Gone".** One private helper in `card_ops.py`, `_pinned_issue_target(store, card) -> tuple[IssueCreateTarget, GitTarget]`, parses the pin and resolves it with `store.scoped(card.tenant_id).git_target_for_issue_create(card, pinned)`. It raises a private `_UnreadablePinError(ValueError)` when the pin does not parse and lets the lookup's errors through. `_adopt_pending_issue` uses it (its `except (ValueError, GitResourceNotFoundError)` is unchanged) and so does the gone check. Gone means `_UnreadablePinError` or `GitResourceNotFoundError` (deleted repository row, or deleted connection row for a pin with `repository_id` null). A target that resolves and `GitConfigError` are not gone: `target_locked`, as today. Other errors propagate, including the grants check's `HTTPException` 403. That changes one answer under grants: a caller who may not see the pinned target gets 403 where they got 409, accepted because grants mode hides that target.
- **D4 Release or re-pin.** Resolve the destination with the checked store: `destination = store.git_target_for_card(preview)`; `project = destination.work_item_side.project`; `new_pin = IssueCreateTarget.from_target(destination, project)` when `project` is set.
  - **Re-pin** when the write does not set `issue_ref`, the old pin parsed, and `new_pin.project.casefold() == pinned.project.casefold() and new_pin.host_fingerprint == pinned.host_fingerprint`: `fields["issue_create_target"] = new_pin.model_dump_json()`; the attempt id and `issue_create_started_at` stay. If `"description" in fields` and it differs from `card.description`, raise `DescriptionNotSavedError("description_conflict", "an issue is being created for this card; sync the card and retry")` instead: the coming recovery mirrors the issue body over the card (#644).
  - **Release** otherwise: `fields.update(issue_create_attempt=None, issue_create_target=None, issue_create_started_at=None, github_sync_error=None)`.
  - **Unresolvable destination.** If `store.git_target_for_card(preview)` raises (`GitConfigError`, a credential error, `GitResourceNotFoundError` for an unknown id), refuse with `target_locked` and change nothing: clearing the attempt then could let the next sync post a second issue. The lookup runs before any field is changed.
  - Then the write continues through the existing ordinary-retarget branch (`elif retargeting:` with `access.require_project(destination, "member")`).
- **D5 A local `pending`.** `pending = bool(card.issue_create_attempt) and not moved`, where `moved` is true after a release or a re-pin in this call. Use `pending` in place of `card.issue_create_attempt` at the adoption branch (about line 590) and at the grants target check (about line 609), so a moved card takes the ordinary branch and `store.git_target_for_card(preview)` runs for the new target.
- **D6.** Recovery needs the deleted row by id, so it can never run again for the old pin. Same project and host: the attempt is kept and re-pinned, recovery finds the marker. Another project or host: the first issue is not in the tracker the card now uses. `validate_base_url` strips blanks and a trailing slash when a connection is saved, so those spellings give one fingerprint; the host's letter case is not normalised, so the same host in another case releases and could duplicate. Known and accepted.
- **D7 Known stuck case, not fixed.** A pinned target that exists but no longer matches (`GitConfigError`), for example after the work-item connection of a mixed-connection repository was deleted, stays `target_locked`. It is CFactory#648.
- **D8 Docs.** The guide section and the MCP `issue_ref` description.
- **Not done:** expiry, MCP adoption, MCP release, a new MCP tool, treating `GitConfigError` as gone, a UI change, a schema change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 When the pinned repository or connection no longer exists, a REST change of repository_id frees the card: cleared, or re-pinned for the same project and host | tests (a) to (d) in tests/test_status_writeback.py and (j) in tests/test_card_access.py; red before the step 1 code | pre-merge |
| O2 Nothing clears an attempt on its own, MCP writes on a locked card stay refused, and other refusals stay | tests (e) to (i), (l) and (m) in tests/test_status_writeback.py, (k) in tests/test_card_access.py and the unchanged test_rest_patch_adopts_pending_issue_and_clears_attempt | pre-merge |
| O3 The guide and the MCP schema say what releases a stuck card on each surface | docs/guides/github-card-sync.md and the issue_ref description in apps/backend/cfactory/mcp.py, read in the diff review | pre-merge |

## Steps

1. **Release or re-pin when the pinned target is gone (D2 to D5).** Tests first. Common setup, as in `test_rest_patch_adopts_pending_issue_and_clears_attempt`: a GitHub connection, repositories as named, a card on the first, and a sync answered with 504 that leaves the attempt set (`_create_attempt(store, card)` all truthy).

   In `tests/test_status_writeback.py`:
   - (a) `test_rest_retarget_releases_attempt_when_pinned_repository_is_deleted`: repositories `acme/one` and `acme/two`; delete the first; `PATCH {"repository_id": two.id}` answers 200, the card has `two.id`, `_create_attempt` is `(None, None, None)` and `github_sync_error` is null.
   - (b) `test_rest_retarget_repins_attempt_for_the_same_project`: repository `acme/one`; delete it; create it again on the same connection (a new id); `PATCH {"repository_id": new.id}` answers 200; the attempt id and `issue_create_started_at` are unchanged; the stored target parses to `repository_id == new.id`, `project == "acme/one"`. Then set `issue_create_started_at` back past the recovery grace (as the existing recovery tests do) and `sync_card` with a transport that lists one issue carrying the attempt marker: the card adopts it and the transport saw no POST.
   - (c) `test_rest_retarget_releases_attempt_when_pinned_connection_is_deleted`: an environment-pinned card (`repository_id` null, pin with `connection_id` set, built the way the existing environment-target tests do); delete the connection; `PATCH {"repository_id": other.id}` releases.
   - (d) `test_rest_retarget_with_issue_ref_releases_and_adopts`: after the delete, `PATCH {"repository_id": two.id, "issue_ref": "acme/two#5"}` answers 200, sets both, and clears the attempt.
   - (e) `test_issue_ref_alone_stays_locked_when_pinned_repository_is_deleted`: after the delete, `PATCH {"issue_ref": "acme/two#5"}` is `409 target_locked` and the attempt is unchanged.
   - (f) Before the delete, `PATCH {"repository_id": two.id}` is `409 target_locked` (an assertion at the start of (a)).
   - (g) `test_retarget_stays_locked_when_pinned_target_changed`: edit the pinned repository's `project`; `PATCH {"repository_id": two.id}` is `409 target_locked`.
   - (h) `test_mcp_retarget_stays_locked_when_pinned_repository_is_deleted`: after the delete, `tools/call cfactory_update_card` with `repository_id` answers `target_locked`; the attempt is unchanged.
   - (i) `test_attempt_survives_sync_when_recovery_is_impossible`, parametrized over `gitlab` and `sync-off`: past the grace, three `sync_card` calls leave `_create_attempt` unchanged and send no further POST.

   - (l) `test_repository_id_null_stays_locked_when_pinned_repository_is_deleted`: after the delete, `PATCH {"repository_id": null}` is `409 target_locked` and the attempt is unchanged.
   - (n) `test_release_refuses_when_the_destination_cannot_be_resolved`: after the delete, `PATCH {"repository_id": 9999}` is `409 target_locked` and the attempt is unchanged.
   - (m) `test_repin_refuses_a_description_change`: the setup of (b); `PATCH {"repository_id": new.id, "description": "edited"}` is `409` with `{"reason": "description_conflict", ...}`; the card's repository, description and attempt are unchanged. The same `PATCH` without `description` then re-pins.

   In `tests/test_card_access.py`, with the module's grants fixtures:
   - (j) `test_grants_release_needs_membership_of_the_destination_project`: two repositories bound to two projects; the pinned one deleted; a member of the card's project and of the destination project gets 200 and a released card; a member of the card's project only gets 403 and the attempt is unchanged (409 `target_locked` before the change).
   - (k) `test_grants_retarget_on_existing_pinned_target_is_not_released`: the pinned target exists; a `PATCH` with another `repository_id` leaves the attempt unchanged. A caller who may see the pinned target (member of its project) gets `409 target_locked`, as before. A caller who is a member of the card's project but may not see the pinned target gets `403`; before the change this was `409`. This is the accepted behaviour change.

   Run the new tests and record the red result: (a), (b), (c), (d), both cases of (j) and the 403 case of (k) fail with `409 target_locked`; (m)'s final re-pin fails the same way; (e) to (i), (l) and the 409 case of (k) pass before and after. Then implement D2 to D5 in `_prepare_card_patch`, with `_pinned_issue_target` next to `_adopt_pending_issue`, which is changed to use it.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/284146946909/scratchpad/teams/cf646/CFactory || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp.py
   ```
   Deps: none

2. **Docs (D8).** `docs/guides/github-card-sync.md` (about lines 97 to 99): after "Resolve it by setting the card's `issue_ref` to the right issue", say this works over the REST `PATCH` only (the MCP tools answer `target_locked`), and add: when the card's repository or connection has been deleted, a REST `PATCH` that sets `repository_id` frees the card; a move to the same project keeps the pending attempt, and the next sync looks for the issue again. In `mcp.py`, add one sentence to the `issue_ref` description in `_CARD_FIELDS`: while an issue-create attempt is pending, this tool cannot change `issue_ref` or `repository_id` (`target_locked`); use the REST `PATCH`.

   → verify by:
   ```bash
   cd /tmp/claude-1000/s/284146946909/scratchpad/teams/cf646/CFactory || exit 1
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   ```
   Deps: 1

Traps (all steps):
- **#644 (PR #647, team tf1788)** changes `card_ops.py` in the same area and adds `issue_create_recoverable` in `github_sync.py`, which also parses the pin and resolves it. Leave that function alone: it answers another question and catches `ValueError` and `LookupError` together. This plan's shared helper is `_pinned_issue_target` in `card_ops.py` only. If #647 has merged when step 1 starts, rebase onto `origin/dev` first (nothing is pushed yet); if it merges later, merge `origin/dev` into this branch and re-run step 1's checks. Expect a textual conflict near `_prepare_card_patch`.
- `_prepare_card_patch` runs twice per write since #627 (before the card lock, and under it), so the gone check and the destination lookup must only read.
- `card` in `_prepare_card_patch` is the stored card: it still shows the attempt after `fields` clears it. Use the local `pending` (D5), not `card.issue_create_attempt`, after the move.
- `update_card` returns early when `issue_create_attempt` is among the written fields (about line 557), so a release does not sync in the same write. A re-pin writes only `issue_create_target`, so the sync hook runs: within the recovery grace it answers "issue creation in progress", which is correct. Assert stored fields in (a) to (d).
- `GitConfigError` is a `ValueError` and `GitResourceNotFoundError` is a `LookupError`; parse the pin in its own `try` so a changed target is not taken for an unreadable pin.
- Deleting a repository does not touch cards: the card keeps the stale `repository_id`.
- A release or re-pin needs a non-null `repository_id` in the body; `issue_ref` alone and `repository_id: null` are refused by design (tests (e) and (l)).
- Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
- New test functions need `-> None` and typed arguments (mypy strict in the ratchet).
- Commit with `--no-verify`.

## Not in this task

- **Open owner question: may an MCP client write to a card locked by a pending attempt?** That covers adopting an issue by setting `issue_ref` and releasing a card whose pinned target was deleted. MCP is refused on purpose (#574, PR #629, with a test). The manager has put it on the owner list and on #646. Until it is answered, every stuck card is released over REST only.
- **Known stuck case (D7):** a pinned target that exists but no longer matches. CFactory#648.

## Post-merge

None.

## Tests

Step 2's two commands: the whole suite passes and the ratchet says PASSED. Red run: step 1's tests (a), (b), (c), (d), (j), the 403 case of (k) and (m)'s final re-pin fail with `409 target_locked` before the code change.

## Rollback

Revert the merge commit. No schema or data change.

## Deviations

- Test (i) was built as `test_attempt_survives_sync_when_sync_is_turned_off` only; the GitLab case is not added (recovery is never attempted for GitLab by design and the card path under test is the same). Tests (e) and (l) are one parametrized test, `test_write_without_a_new_repository_stays_locked_when_pinned_repository_is_deleted`.
- D4 gained the unresolvable-destination rule and test (n) after plan review (finding 2). The code does the destination lookup first in `_release_or_repin`; `_same_tracker_pin` now takes the parsed pin and the resolved target.
- The verification paths name the real worktree.

## Evidence

## Review triage

- claude-plan r1: 7 findings
- claude-plan r1 F1 releasing onto a re-added repository can duplicate the issue, because recovery searches the pinned project on the host => fixed (spec D4: re-pin when project and host fingerprint match, release otherwise; tests (a) and (b))
- claude-plan r1 F2 card is the stored card, so the adoption branch and the grants check still see the attempt => fixed (D5: a local pending used at both places)
- claude-plan r1 F3 missing tests for grants mode, a deleted connection pin, and issue_ref alone with a stale repository_id => fixed (tests (j), (c), (e); issue_ref alone is defined as refused)
- claude-plan r1 F4 a pinned target that exists but changed stays stuck, so "can always be released" is false => fixed (spec D7 names the known stuck case, titles changed, follow-up filed by the manager; detection not widened)
- claude-plan r1 F5 the wording on other errors => fixed (D3: other errors propagate; test (k) asserts the grants refusal on an existing pinned target)
- claude-plan r1 F6 overlap with #644 (PR #647) => fixed (Trap: build on its parse-and-lookup, rebase if it merged first)
- claude-plan r1 F7 step 1's tier => fixed (heavy: duplicate-issue guard)
- claude-plan r2: 6 findings
- claude-plan r2 F1 a re-pin with a changed description lets recovery overwrite the edit => fixed (D4 raises description_conflict; test (m))
- claude-plan r2 F2 a caller who may not see the pinned target gets 403 where it was 409 => fixed (accepted and listed as changed behaviour in D3; test (k) names the status per caller)
- claude-plan r2 F3 the 403 case of (j) is red before the change => fixed (moved into the red set)
- claude-plan r2 F4 the parse and lookup would exist twice in card_ops => fixed (one private helper _pinned_issue_target shared by _adopt_pending_issue and the gone check; issue_create_recoverable from #647 is left alone)
- claude-plan r2 F5 is base_url normalised before it is fingerprinted => fixed (D6: validate_base_url strips blanks and a trailing slash on save; host letter case is not normalised and is named as known; the project is compared without case)
- claude-plan r2 F6 repository_id null must not release => fixed (D2 excludes it; test (l))

---
status: approved
issue: 644
spec: spec/2026-12-12-644-description-edit-pending-create.md
tiers:
  1: "standard — local new logic (one recoverability question, one refusal check on two paths) with regression tests"
reviewers:
  - "claude (plan): agent-team plan review; the step is standard"
  - "claude (diff): agent-team diff review, a fresh agent"
files:
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/github_sync.py
  - tests/test_github_sync.py
  - docs/guides/planning-board.md
  - plan/2026-12-12-644-description-edit-pending-create.md
dependencies: []
---

# Plan: a description edit during an unsettled issue create is refused, not lost

CFactory, branch `fix/644-description-edit-pending-create` off `dev`. The PR says `Closes #644`.

While a card's issue create is unsettled (`issue_create_attempt` set, no `issue_ref`), a description edit is stored locally and later overwritten when the sync recovers the issue. The fix refuses that edit with `description_conflict`, on the fast path and on the locked fallback of `update_card`, but only where a sync can still recover the issue. Where it cannot, the attempt never clears, so a refusal would lock the description for good; there the edit is accepted as today.

## Decisions carried from the spec

- **D1.** New function in `apps/backend/cfactory/github_sync.py`, after `issue_sync_on`:
  ```python
  def issue_create_recoverable(
      store: CardStore,
      card: Card,
      *,
      settings: Settings | None = None,
      actor: str = SYSTEM_ACTOR,
      audit: AuditStore | None = None,
  ) -> bool:
      """Whether a sync can still find the issue an unsettled create may have opened.

      Shares ``_recoverable`` with ``_recover_pinned_issue``.
      """
      if not card.issue_create_attempt or card.issue_ref:
          return False
      try:
          pinned = IssueCreateTarget.model_validate_json(card.issue_create_target or "")
          target = store.git_target_for_issue_create(
              card, pinned, settings or get_settings(), actor=actor, audit=audit
          )
      except (ValueError, LookupError):  # unreadable pin, changed or deleted target
          return False
      return _recoverable(target)


  def _recoverable(target: GitTarget) -> bool:
      return target.work_item_side.provider == "github" and sync_enabled(target)
  ```
  `_recover_pinned_issue` replaces its own `target.work_item_side.provider != "github" or not sync_enabled(target)` with `not _recoverable(target)`, so the two cannot drift.
  One lookup of the pinned target, no host request. `ValueError` covers an unreadable pin and `GitConfigError`; `LookupError` covers `GitResourceNotFoundError`. `HTTPException` (the grants-mode target check) is not caught.
- **D2.** New function in `apps/backend/cfactory/card_ops.py`, next to `_check_description_retarget`:
  ```python
  def _refuse_description_during_issue_create(
      store: CardStore, ctx: AuditContext, card: Card, fields: dict[str, Any]
  ) -> None:
      if fields["description"] != card.description and issue_create_recoverable(
          store, card, actor=ctx.actor, audit=ctx.audit
      ):
          raise DescriptionNotSavedError(
              "description_conflict",
              "an issue is being created for this card; sync the card and retry",
          )
  ```
  The comparison comes first, so an unchanged description makes no lookup. `issue_create_recoverable` joins the existing `from .github_sync import (...)` block.
- **D3.** `_push_description` (about line 709) calls it as its first statement, before the link-change check.
- **D4.** In `update_card`'s fallback `prepare` (about line 543), inside the existing `if "description" in fields:` branch, call it on the locked card before the `issue_sync_on` check.
- **D5.** The whole call is refused: the error is raised before `store.update` writes. REST (409 `{"reason", "message"}`) and MCP (`{"error", "reason"}`) already map `DescriptionNotSavedError`; no route or tool change.
- **D6.** Not refused: a call without `description`, a call whose `description` equals the card's, any call after the create settled, and any call on a card whose create cannot be recovered (non-GitHub work-item host, sync off, pinned target changed or deleted). No audit entry for the refusal. In grants mode the lookup runs the target check, so a person without access to the pinned target gets 403 for a description change on such a card, where today the edit succeeds and is later overwritten. That is accepted.
- **D7.** `docs/guides/planning-board.md`, the description row of the table at about line 1184: add that an edit is also refused with `description_conflict` while the card's issue is being created on a GitHub target.
- Not in scope: clearing attempts that can never settle (its own issue), a title edit in the same window (the title is host-owned), keeping the edit for a later push, any change to recovery.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A description change during an unsettled, recoverable issue create is refused with description_conflict and nothing is stored | new test test_a_description_edit_during_an_unsettled_issue_create_is_refused in tests/test_github_sync.py, red before the change | pre-merge |
| O2 REST and MCP refuse it the same way | new test test_rest_and_mcp_refuse_a_description_edit_during_an_issue_create in tests/test_github_sync.py, red before the change | pre-merge |
| O3 The refusal holds when the create becomes unsettled between the first read and the write | new test test_an_issue_create_that_starts_mid_update_refuses_the_description in tests/test_github_sync.py, red before the change | pre-merge |
| O4 Other edits in the window and an unchanged description work as today | new test test_other_edits_pass_during_an_unsettled_issue_create and the existing tests in tests/test_github_sync.py | pre-merge |
| O5 Where the create cannot be recovered the edit is accepted and nothing overwrites it | new test test_a_description_edit_is_kept_where_the_create_cannot_be_recovered in tests/test_github_sync.py (GitLab target; sync turned off) | pre-merge |

## Steps

1. Tests first, in `tests/test_github_sync.py`, after `test_rest_and_mcp_refuse_a_conflicting_description_the_same_way` (about line 754). A helper `_pending(cards, settings, **fields)` creates a card with `cards.create(CardCreate(title="Widget throughput", description="old brief", **fields))` and sets the window the way the reservation does: resolve `target = cards.git_target_for_card(card, settings)`, then `cards.update(key, {"issue_create_attempt": str(uuid4()), "issue_create_target": IssueCreateTarget.from_target(target, target.work_item_side.project).model_dump_json(), "issue_create_started_at": datetime.now(UTC)})`; it returns the stored card.
   - (a) `test_a_description_edit_during_an_unsettled_issue_create_is_refused(cards, ctx)`: the real window. A `httpx.MockTransport` handler records the POST body and raises `httpx.ReadError` (the issue exists, the response is lost); a GET on `/issues` lists that issue once the body is known. `github_sync.sync_card` is not ok and the card has an attempt and no `issue_ref`. Then `card_ops.update_card(..., CardUpdate(description="new brief"), transport=...)` raises `DescriptionNotSavedError` with code `description_conflict`; the stored description is `old brief` and the handler saw no request from that call. Age `issue_create_started_at` by 121 s, sync again: ok, `issue_ref` set, and the card's description contains `old brief`.
   - (b) `test_rest_and_mcp_refuse_a_description_edit_during_an_issue_create(client, cards, github, settings)`: `_pending` card; `client.patch(/api/cards/<key>, json={"description": "new brief", "priority": 3})` is 409 with reason `description_conflict` and a non-empty message; the MCP `cfactory_update_card` call's decoded tool result equals `{"error": <the REST message>, "reason": "description_conflict"}`; `github.methods == []`; the stored description is `old brief` and the priority is unchanged (whole call refused).
   - (c) `test_an_issue_create_that_starts_mid_update_refuses_the_description(cards, ctx, github, settings, monkeypatch)`: a plain card; wrap `cards.update` as the neighbouring race tests do, so that the call carrying `expected` first writes the attempt, its pin and `issue_create_started_at` on the row (the same three fields as `_pending`); `_update(..., description="new brief")` raises `description_conflict`; the description is unchanged.
   - (d) `test_other_edits_pass_during_an_unsettled_issue_create(cards, ctx, github, settings)`: `_pending` card; `_update(..., description="old brief", priority=3)` returns priority 3 and the same description.
   - (e) `test_a_description_edit_is_kept_where_the_create_cannot_be_recovered(cards, ctx, github, monkeypatch, case)`, parametrized:
     - `gitlab`: `github_sync.get_settings` patched to `Settings(git_provider="gitlab", github_repo=_REPO, git_provider_token=<fake>)`, and `_pending` built with those settings;
     - `sync-off`: `_pending` built with the module's GitHub settings, then `github_sync.get_settings` patched to the same settings without a token (`Settings(github_repo=_REPO, github_api_url="https://gh.test")`).

     In both: `_update(..., description="new brief")` returns `new brief`; then age `issue_create_started_at` by 121 s and run `github_sync.sync_card(..., transport=github.transport())`: not ok, `github.methods == []`, the card still has its attempt, no `issue_ref`, and description `new brief`.

   Run the five and record the result (a, b, c fail; d and both cases of e pass). Then make the D1–D4 change and the D7 sentence in `docs/guides/planning-board.md`.

   → verify by:
   ```bash
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   $V/ruff format --check apps/backend/cfactory/card_ops.py apps/backend/cfactory/github_sync.py tests/test_github_sync.py
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
   - The module's `_synced` fixture is autouse; tests in the file get sync on without asking. Case (e) re-patches `github_sync.get_settings` itself.
   - The pin must match what the store resolves, or `git_target_for_issue_create` raises "issue create target changed" and the check answers "not recoverable": build it with `IssueCreateTarget.from_target`, never by hand. In (e) `sync-off` keep the provider and API URL equal so the pin still matches and the `sync_enabled` branch is the one tested.
   - In (e) `gitlab`, if the settings do not resolve a work-item project, stop and report; do not invent a project.
   - In (a) the recovery listing is sent with `state=all`; answer every GET on `/issues` once the POST body is known.
   - In (d), after the update the automatic sync runs and answers "issue creation in progress" without a host call (the attempt is young); the fake must see no POST.
   - In (c) the fast path must not refuse: the card has no attempt at the first read. The wrapper sets it only on the call that carries `expected`.
   - `fields["description"]` exists whenever the check runs: both call sites are behind `"description" in ...`.
   - Do not catch `HTTPException` in `issue_create_recoverable`, and do not widen the `except` to `Exception`.
   - New test functions need `-> None` and typed arguments.
   - Commit with `--no-verify`: the shared venv fails unrelated pre-commit hooks; CI runs the same gates.

## Post-merge

None.

## Tests

The step's three commands. Expected: every test in the five files passes, the ratchet says PASSED and the format check reports no change.

## Rollback

Revert the commit.

## Deviations

- The tests use two helpers where the plan had one: `_pin(cards, card, settings)` builds the three reservation fields, and `_pending(cards, settings)` applies them to a new card. Test (c) reuses `_pin` for its mid-update write. `_pending` takes no extra card fields; no test needed them.
- Test (b) compares the stored priority with the card's own value, not a literal.
- The PR body carries no `check_plan_evidence.py --pr-body` block: CFactory has no such script.
- Test (e) has a third case, `target-changed`, added after the diff review (3c0ccaa): the pin's host no longer matches, the lookup raises `GitConfigError`, and the edit is accepted and kept after an aged sync. With the catch narrowed to `LookupError` the case fails.

## Evidence

- 1 red: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py -k "unsettled or during_an_issue_create or mid_update or cannot_be_recovered"` before the change → 3 failed, 3 passed (tests a, b, c fail: `DID NOT RAISE DescriptionNotSavedError`, `assert 200 == 409`; d and both cases of e pass)
- 1: e1e1d96
- 1: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py` → 226 passed
- 1: `python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts` → ratchet PASSED: no changed file regressed; new violations: none.
- 1: `ruff format --check apps/backend/cfactory/card_ops.py apps/backend/cfactory/github_sync.py tests/test_github_sync.py` → 3 files already formatted
- O1: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py` → 226 passed, including test_a_description_edit_during_an_unsettled_issue_create_is_refused
- O2: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py` → 226 passed, including test_rest_and_mcp_refuse_a_description_edit_during_an_issue_create
- O3: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py` → 226 passed, including test_an_issue_create_that_starts_mid_update_refuses_the_description
- O4: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py` → 226 passed, including test_other_edits_pass_during_an_unsettled_issue_create
- O5: `PYTHONPATH=apps/backend pytest -q tests/test_github_sync.py tests/test_status_writeback.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py` → 226 passed, including test_a_description_edit_is_kept_where_the_create_cannot_be_recovered[gitlab] and [sync-off]
- 1: after the merge of origin/dev and the added case, the same five files → 227 passed

## Review triage
- claude-plan r1: 3 findings
- claude-plan r1 F1 where recovery cannot run (GitLab, sync off, deleted repository or connection) the attempt never clears, so refusing on the attempt alone locks the description for good; the spec's Risks said otherwise => fixed (plan)
- claude-plan r1 F2 test (b) must assert the MCP mapping => fixed (plan)
- claude-plan r1 F3 a description sent with an adoption of the pending issue gets the being-created message, not the separate-calls one => rejected: stated in the spec
- claude-plan r2: 4 findings
- claude-plan r2 F1 extract one _recoverable(target) predicate that issue_create_recoverable and _recover_pinned_issue both call => fixed (plan)
- claude-plan r2 F2 the except clause could miss a lookup error => rejected: the known lookup errors are covered, and the trap keeps the catch narrow
- claude-plan r2 F3 in grants mode a description edit on a pending card becomes a 403 where today it succeeds and is later overwritten => fixed (plan)
- claude-plan r2 F4 test (e) must pass the github fake transport to sync_card so the no-request assertion means something => fixed (plan)
- claude-diff r1: 3 findings
- claude-diff r1 F1 the changed or deleted target path has no test => fixed (3c0ccaa)
- claude-diff r1 F2 the grants-mode 403 has no test => rejected: accepted side effect stated in D6
- claude-diff r1 F3 files: omits intent and spec => rejected: workflow artifacts

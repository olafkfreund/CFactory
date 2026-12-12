---
status: draft
issue: 644
spec: spec/2026-12-12-644-description-edit-pending-create.md
tiers:
  1: "standard — local new logic (one refusal check on two paths) with regression tests"
reviewers:
  - "claude (plan): agent-team plan review; the step is standard"
  - "claude (diff): agent-team diff review, a fresh agent"
files:
  - apps/backend/cfactory/card_ops.py
  - tests/test_github_sync.py
  - docs/guides/planning-board.md
  - plan/2026-12-12-644-description-edit-pending-create.md
dependencies: []
---

# Plan: a description edit during an unsettled issue create is refused, not lost

CFactory, branch `fix/644-description-edit-pending-create` off `dev`. The PR says `Closes #644`.

While a card's issue create is unsettled (`issue_create_attempt` set, no `issue_ref`), a description edit is stored locally and later overwritten when the sync recovers the issue. The fix refuses that edit with `description_conflict`, on the fast path and on the locked fallback of `update_card`.

## Decisions carried from the spec

- **D1.** New function in `apps/backend/cfactory/card_ops.py`, next to `_check_description_retarget`:
  ```python
  def _refuse_description_during_issue_create(card: Card, fields: dict[str, Any]) -> None:
      if (
          card.issue_create_attempt
          and not card.issue_ref
          and fields["description"] != card.description
      ):
          raise DescriptionNotSavedError(
              "description_conflict",
              "an issue is being created for this card; sync the card and retry",
          )
  ```
  It reads only the card: no target lookup, no host request. A set attempt already means sync was on when it was reserved.
- **D2.** `_push_description` (about line 709) calls it as its first statement, before the link-change check.
- **D3.** In `update_card`'s fallback `prepare` (about line 543), inside the existing `if "description" in fields:` branch, call it on the locked card before the `issue_sync_on` check.
- **D4.** The whole call is refused: the error is raised before `store.update` writes. REST (409 `{"reason", "message"}`) and MCP (`{"error", "reason"}`) already map `DescriptionNotSavedError`; no route or tool change.
- **D5.** Not refused: a call without `description`, a call whose `description` equals the card's, any call after the create settled. No audit entry for the refusal.
- **D6.** `docs/guides/planning-board.md`, the description row of the table at about line 1184: add that an edit is also refused with `description_conflict` while the card's issue is being created.
- Not in scope: a title edit in the same window (the title is host-owned), keeping the edit for a later push, any change to recovery.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A description change during an unsettled issue create is refused with description_conflict and nothing is stored | new test test_a_description_edit_during_an_unsettled_issue_create_is_refused in tests/test_github_sync.py, red before the change | pre-merge |
| O2 REST and MCP refuse it the same way | new test test_rest_and_mcp_refuse_a_description_edit_during_an_issue_create in tests/test_github_sync.py, red before the change | pre-merge |
| O3 The refusal holds when the create becomes unsettled between the first read and the write | new test test_an_issue_create_that_starts_mid_update_refuses_the_description in tests/test_github_sync.py, red before the change | pre-merge |
| O4 Other edits in the window and an unchanged description work as today | new test test_other_edits_pass_during_an_unsettled_issue_create and the existing tests in tests/test_github_sync.py | pre-merge |

## Steps

1. Tests first, in `tests/test_github_sync.py`, after `test_rest_and_mcp_refuse_a_conflicting_description_the_same_way` (about line 754). A helper `_pending(cards, **fields)` creates a card with `cards.create(CardCreate(title="Widget throughput", description="old brief", **fields))` and sets the window directly: `cards.update(key, {"issue_create_attempt": str(uuid4()), "issue_create_started_at": datetime.now(UTC)})`, returning the stored card.
   - (a) `test_a_description_edit_during_an_unsettled_issue_create_is_refused(cards, ctx)`: the real window. A `httpx.MockTransport` handler records the POST body and raises `httpx.ReadError` (the issue exists, the response is lost); a GET on `/issues` lists that issue once the body is known. `github_sync.sync_card` is not ok and the card has an attempt and no `issue_ref`. Then `card_ops.update_card(..., CardUpdate(description="new brief"), transport=...)` raises `DescriptionNotSavedError` with code `description_conflict`; the stored description is `old brief` and the handler saw no request from that call. Age `issue_create_started_at` by 121 s, sync again: ok, `issue_ref` set, and the card's description contains `old brief`.
   - (b) `test_rest_and_mcp_refuse_a_description_edit_during_an_issue_create(client, cards, github)`: `_pending` card; `client.patch(/api/cards/<key>, json={"description": "new brief", "priority": 3})` is 409 with reason `description_conflict` and a message; the MCP `cfactory_update_card` call answers the same reason and `error == ` the REST message; `github.methods == []`; the stored description is `old brief` and the priority is unchanged (whole call refused).
   - (c) `test_an_issue_create_that_starts_mid_update_refuses_the_description(cards, ctx, github, monkeypatch)`: a plain card; wrap `cards.update` as the neighbouring race tests do, so that the call carrying `expected` first sets `issue_create_attempt` on the row; `_update(..., description="new brief")` raises `description_conflict`; the description is unchanged.
   - (d) `test_other_edits_pass_during_an_unsettled_issue_create(cards, ctx, github)`: `_pending` card; `_update(..., description="old brief", priority=3)` returns priority 3 and the same description.

   Run the four and record the result (a, b, c fail; d passes). Then make the D1–D3 change in `card_ops.py` and the D6 sentence in `docs/guides/planning-board.md`.

   → verify by:
   ```bash
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_github_sync.py tests/test_cards_api.py tests/test_card_access.py tests/test_mcp_board_tools.py
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   $V/ruff format --check apps/backend/cfactory/card_ops.py tests/test_github_sync.py
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
   - The module's `_synced` fixture is autouse; tests in the file get sync on without asking.
   - In (a) the recovery listing is sent with `state=all`; answer every GET on `/issues` once the POST body is known.
   - In (d), after the update the automatic sync runs and answers "issue creation in progress" without a host call (the attempt is young); the fake must see no POST.
   - In (c) the fast path must not refuse: the card has no attempt at the first read. The wrapper sets it only on the call that carries `expected`.
   - `fields["description"]` exists whenever the check runs: both call sites are behind `"description" in ...`.
   - New test functions need `-> None` and typed arguments.
   - Commit with `--no-verify`: the shared venv fails unrelated pre-commit hooks; CI runs the same gates.

## Post-merge

None.

## Tests

The step's three commands. Expected: every test in the four files passes, the ratchet says PASSED and the format check reports no change.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

## Review triage

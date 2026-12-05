---
status: approved
issue: 585
intent: intent/2026-12-05-585-durable-card-description.md
---

# Spec: Durable card description through MCP create/update and issue sync

## Design

The existing law stays: for a card that tracks an issue, `description` is the issue body (`github_sync._mirror`, RFC-0020 section 3.6). What changes is that a caller-supplied description on such a card is now written to the host first, and stored on the card only if that write succeeded.

### D1. MCP schema

`apps/backend/cfactory/mcp.py` `_CARD_FIELDS` gains `description` (`["string", "null"]`; `null` clears it). It feeds both `cfactory_create_card` and `cfactory_update_card`. The update tool text names the field and the conflict. The handlers already pass arguments to `CardCreate` / `CardUpdate`, which accept the field.

### D2. New issue body

`github_sync._issue_body` emits, in order: the `_Planned on the CFactory board as ...` marker, the card's description (when set), the acceptance criteria. After the issue is opened the existing mirror stores the whole body as the card's description, so the returned card shows what the host saved.

### D3. Provider write

`apps/backend/cfactory/git_providers.py` gets one coroutine, `update_issue_body(provider, number, body) -> IssueData`:

- `HttpGitHubProvider`: a new method, `PATCH /repos/{repo}/issues/{n}` with `{"body": body}`.
- vendored `GitLabProvider`: a local helper that uses the provider's own `_client()` and `_parse_issue_data`, `PUT /api/v4/projects/{id}/issues/{iid}` with `{"description": body}`.
- any other provider (Azure DevOps, Jira): raises `NotImplementedError`, which the caller reports as "not saved".

The `IssueProvider` protocol is **not** widened. Vendored providers must satisfy it structurally, they have no such method, and the vendored tree is drift-gated.

### D4. Version check: compare bodies, no watermark

`github_sync.push_description(store, card, description, ...)` runs for a card that has a valid `issue_ref`, on a tenant with sync on:

1. Fetch the issue.
2. If the host body already equals the supplied description: nothing to write, success.
3. If the host body differs from the card's stored description (the body the card last mirrored): refuse with `description_conflict`. Somebody edited the issue since the card last saw it.
4. Otherwise write the body with D3 and return the body the host answered with.

Empty and `null` are the same value in every comparison, as in the mirror (`issue.body or None`).

No new column and no migration: the card's stored description is the last mirrored body, because after this change no path stores an unsaved description on a linked card. A card that diverged before this change gets a conflict until it is synced once, which is the safe direction.

`updated_at` is not used: it changes on every comment and label, so it would refuse most legitimate writes, and it would need a stored watermark.

### D5. Failure is a conflict, not a partial outcome

`card_ops` raises one transport-neutral `DescriptionNotSavedError(code, message)` **before** `store.update`:

- `description_conflict`: the host body changed since the card last mirrored it, or the card has not mirrored this issue yet (see D6).
- `description_not_saved`: the provider call failed or the provider cannot update a body. The message carries a log reference id, never the exception text (same rule as `sync_card`).

The whole update is refused: no field is stored, `_github` and `_intake` do not run, so nothing is dispatched. REST renders `409 {"reason": code, "message": ...}`; MCP renders `{"error": message, "reason": code}`. Both match how `StageRefusedError` is rendered today.

Audit (`kind="push_card_description"`): `ok=True` only when the body was actually written; `ok=False` when the push refused or failed (conflict, provider error). No entry for the equal-body no-op and none for a D6 refusal.

The write gate is the one card writes already have: an explicit caller request that names `description`, the `write` scope, and the audit entry. The same call already opens an issue and dispatches a build under that gate. This is a recorded exception to `AGENTS.md:91-94` (every upstream write waits for a human click): CFactory#585 asks for this write on the MCP path, where the human approval is RFactory's proposal approval, which CFactory cannot observe. No background path pushes a body.

If `store.update` fails after the body was written, the error propagates, `_github` and `_intake` do not run, and the card keeps its old description until its next sync mirrors the saved body. The host is never behind the card.

### D6. A description cannot travel with a link change

A card has not mirrored an issue when the same call sets or moves its link:

- `create_card` with both `issue_ref` and a non-empty `description`,
- `update_card` that supplies `description` and also changes `issue_ref` or `repository_id` (set, re-point, clear or move).

When the card's current link or the requested link is on a sync-on target, both are refused with `description_conflict` before anything is stored or sent. The message says to change the link and the description in separate calls. There is no body the card could have seen, so there is nothing to check a version against, and within one call a push only happens with the link unchanged.

### D7. Order in `update_card`

1. Load the card; refuse investigation cards (unchanged).
2. If `description` is among the supplied fields: D6 check, then `push_description`. On success replace the supplied description with the body the host returned.
3. `store.update`, audit, `_github` (mirror reads back the saved body), `_intake`.

The returned card therefore carries the post-sync description.

### D8. Unchanged

- Sync-off tenants, and cards with no issue: the description is stored locally, exactly as today.
- `issue_import._mapping` stays host-wins.
- An unlinked card that later reaches `ready` opens its issue with the description (D2).

## Alternatives rejected

- **Typed partial outcome** (store the other fields, report the description as unsaved): two states for one call, and the caller must inspect the result to know whether its brief is live. A refusal is one state and cannot be missed.
- **`updated_at` watermark column**: needs a migration and refuses a write whenever anyone commented.
- **Widening `IssueProvider`**: breaks structural conformance of the vendored providers, or forces an edit to drift-gated code.
- **Writing the description into a delimited section of the issue body**: makes the body a two-owner field and needs a parser; `description` is already the whole body for a linked card.
- **Filling an empty issue body on adoption**: would write to the host before the card exists; if the create then fails (duplicate `issue_ref`), the host has been changed for a card that was never made.
- **Rolling back a create by deleting the card**: a delete leaves a tombstone that hides the issue from import.

## Risks

- **Lost update on the host**: neither GitHub nor GitLab offers a conditional issue update, so an edit made between the fetch and the write is overwritten. The window is one request. Accepted and marked in code with a `shortcut:` comment.
- **Concurrent CFactory calls** on one card (one writes the description, one re-links it) are not serialized; `CardStore` has no lock. Worst case the old issue receives the body requested while the card was linked to it; the mirror then gives the card the new issue's body, so dispatch still uses the tracked issue's body. Accepted.
- **Aliases**: `cfactory_move_card` and `cfactory_reprioritise_card` share the update handler and the endpoint does not enforce a tool's schema, so a raw call naming `description` behaves like `cfactory_update_card`. Same scope and audit; accepted.
- **The description replaces the whole body** of a linked issue, including the board marker and the acceptance-criteria section the card wrote when it opened the issue. This is the existing meaning of `description` on a linked card; the guide says so.
- **Behaviour change**: a REST or MCP caller that sent a description for a linked card used to get 200 and a silently replaced value; it now gets either a saved description or a 409. Create with `issue_ref` plus `description` now gets a 409 on sync-on tenants. The cockpit does not send `description` on writes.
- **Two extra host requests** (fetch, write) on a description update of a linked card.
- Azure DevOps and Jira work-item hosts answer `description_not_saved` for a linked card until their providers gain a body update.

## Verification

- `tests/test_mcp_board_tools.py`: both schemas list `description`; create and update round-trip it over MCP and REST.
- `tests/test_github_sync.py`: a new issue body holds marker, description and criteria; a linked update patches the body and the returned card shows it; a stale host body gives `description_conflict` with no PATCH, no dispatch and the card unchanged; a failing PATCH gives `description_not_saved`; create with `issue_ref` and `description` is refused and no card exists; sync-off keeps the local description; REST answers 409 and MCP answers the same `reason`.
- `tests/test_git_providers.py`: the GitLab path sends `PUT .../issues/{iid}` with `description` and the card shows the saved body; a stale body is a conflict.
- `python3 scripts/dump_api_contract.py --check` stays green (or the contract file is regenerated).
- Full backend suite: `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest`.

---
status: approved
issue: 585
spec: spec/2026-12-05-585-durable-card-description.md
coders:        # this wave is Fable-only: every step is done by a Claude team member
  1: claude    # independent: schema-only edit with its own test
  2: claude    # independent: one pure function with its own test
  3: claude    # independent: provider write with its own provider-level tests
  4: claude    # sequential after 3, same Claude team
  5: claude    # sequential after 4, same Claude team
  6: claude    # documentation, after 5
  7: claude    # final verification
  8: agy       # owner (2026-12-12): Codex and agy work as parallel teams; heavy and long
  9: agy       # same session as step 8
tiers:
  1: "light — two dict/text edits in one file, checked by an existing test module"
  2: "light — one small pure function, checked by a new assertion on the request body"
  3: "standard — new outbound write on two providers, each with a regression test"
  4: "heavy — check-then-write against the record of truth; a wrong check overwrites someone's issue body"
  5: "standard — local wiring in card_ops and two error renderers, with REST/MCP regression tests"
  6: "light — documentation only"
  7: "light — runs existing checks"
  8: "heavy — merge of 25 dev commits (grants authorization, #627 lock split) into card_ops, github_sync, git_providers and routes_cards; a wrong resolution drops an authorization check"
  9: "heavy — security: an issue-body write must go only to a repository the caller is authorized for (diff review round 3 P1)"
reviewers:
  - codex # plan review of this draft before approval
  - codex # diff review after the last step, given only this plan, git diff and the reviewer contract
  - claude (diff) # steps 8-9 are implemented by agy; Claude reviews the merged diff
files:
  - intent/2026-12-05-585-durable-card-description.md
  - spec/2026-12-05-585-durable-card-description.md
  - plan/2026-12-05-585-durable-card-description.md
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/github_sync.py
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/routes_cards.py
  - tests/test_mcp_board_tools.py
  - tests/test_github_sync.py
  - tests/test_git_providers.py
  - docs/guides/planning-board.md
  - docs/guides/github-card-sync.md
  - apps/frontend-web/src/api-contract.json # only if step 7's contract check asks for a regeneration
  - openapi.yaml # only if step 7's contract check asks for a regeneration
dependencies: []
---

# Plan: Durable card description through MCP create/update and issue sync

## Approved decisions (copied from the spec)

- **Law kept**: on a card with an `issue_ref`, `description` IS the issue body. The host stays the record of truth.
- **D1** `description` (`["string", "null"]`) joins `_CARD_FIELDS` in `mcp.py`; it feeds both the create and the update tool.
- **D2** A new issue's body is: board marker, then the description (if set), then the acceptance criteria.
- **D3** One coroutine `update_issue_body(provider, number, body) -> IssueData` in `git_providers.py`. GitHub: `PATCH /repos/{repo}/issues/{n}` `{"body": ...}`. GitLab: `PUT /api/v4/projects/{id}/issues/{iid}` `{"description": ...}`. Any other provider raises `NotImplementedError`. The `IssueProvider` protocol is NOT widened and nothing under `apps/backend/runners/` is edited.
- **D4** Version check by body comparison, no new column, no migration. For a linked card on a sync-on tenant: fetch the issue; host body equals the supplied description → success without a write; host body differs from the card's stored description → `description_conflict`; otherwise write and return the body the host answered with. `None` and `""` are equal.
- **D5** Failure is a refusal of the whole call, raised before `store.update`: `DescriptionNotSavedError(code, message)` with code `description_conflict` or `description_not_saved`. Nothing is stored, `_github` and `_intake` do not run. REST: `409 {"reason": code, "message": message}`. MCP: `{"error": message, "reason": code}`. Audit (`kind="push_card_description"`): `ok=True` only when the body was actually written; `ok=False` when `maybe_push_description` refused or failed (conflict, provider error). No entry for the equal-body no-op and none for a D6 refusal.
- **D6** A description cannot travel with a link change. `create_card` with `issue_ref` and a non-empty `description` is refused with `description_conflict` when that issue is on a sync-on target. `update_card` that supplies `description` and also changes `issue_ref` or `repository_id` (set, re-point, clear, or move) is refused with `description_conflict` when the card's current link or the requested link is on a sync-on target. Both are refused before anything is stored or sent, so within one call a push only happens with the link unchanged. A second, concurrent call that re-links the card between this call's load and its write is not serialized (see Known limits).
- **D9** The write gate is the one card writes already have: an explicit caller request that names `description`, the `write` scope, and an audit entry. It is the same gate under which the same call already opens an issue (`create_issue`) and dispatches a build. No background path pushes a body. This is a recorded exception to `AGENTS.md:91-94` (every upstream write waits for a human click): CFactory#585 asks for this write on the MCP path, where the human approval is RFactory's proposal approval, which CFactory cannot observe. The PR description must repeat this exception so the owner sees it at review.
- **D10** If `store.update` fails after the body was written, the error propagates unchanged, `_github` and `_intake` do not run, and the card keeps its old description until its next sync mirrors the saved body. The host is never behind the card.
- **D7** `update_card` order: load, refuse investigation cards, D6 check, push, replace the supplied description by the saved body, `store.update`, audit, `_github`, `_intake`.
- **D8** Sync-off tenants and unlinked cards keep today's behaviour. `issue_import.py` is not changed.

## Steps

1. `apps/backend/cfactory/mcp.py:184-219` (`_CARD_FIELDS`) and `:319-331` (`cfactory_update_card`): add after the `title` entry
   `"description": {"type": ["string", "null"], "description": ...}`. The text says: free-form markdown brief; on a card that tracks an issue it is the issue body, the call writes it to the issue and is refused with reason `description_conflict` when the issue body changed since the card last synced; `null` clears it. In the update tool's description add `description` to the listed fields. Do not touch the handlers (`_tool_create_card` `:1359`, `_tool_update_card` `:1364`): they already pass every argument to `CardCreate` / `CardUpdate`.
   Test in `tests/test_mcp_board_tools.py`: `tools/list` shows `description` in both tools' `inputSchema.properties`; create a card with a description over MCP and read it back over REST; update it over MCP and read it back (this module runs with sync off, so the value is stored locally).
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_mcp_board_tools.py -q`
   Deps: none
   Traps: `CardCreate`/`CardUpdate` are `extra="forbid"`; do not add a second validation layer. `cfactory_move_card` and `cfactory_reprioritise_card` have their own schemas and must not gain the field.

2. `apps/backend/cfactory/github_sync.py:151-157` (`_issue_body`): after the marker line, when `card.description` is set, append a blank line and the description; then the existing acceptance-criteria block unchanged.
   Test in `tests/test_github_sync.py`: first make `FakeGitHub` (`:72-92`) keep the `body` of a POSTed issue in `self.issue`, so the mirror returns what was saved. Then: a `ready` card with a description opens an issue whose POST body (`json.loads(github.posts[0].content)["body"]`) starts with the marker and contains the description and `- [ ] p99 < 100ms`, and the card RETURNED by `create_card` has exactly that saved body as its description; a card without a description produces the body it produces today.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_github_sync.py -q`
   Deps: none
   Traps: `FakeGitHub` answers every request with `self.issue`, which has no `body` today, so without the fake change the mirror clears the card's description after create and the returned-card assertion cannot pass. The dispatch into the factory POSTs through the same transport: only an issue-creation POST (path ends `/issues`) may update `self.issue`.

3. `apps/backend/cfactory/git_providers.py`:
   - `HttpGitHubProvider`, after `fetch_issue` (`:378-382`): `async def update_issue_body(self, number: IssueRef, body: str) -> IssueData` — `PATCH /repos/{self._repo}/issues/{as_issue_int(number, 'GitHub')}` with `json={"body": body}`, `raise_for_status()`, return `self._parse_issue(resp.json())`. Same client and shape as `create_issue` (`:361-376`).
   - Module level, before `build_provider` (`:979`): `async def update_issue_body(provider: IssueProvider, number: IssueRef, body: str) -> IssueData`. `isinstance(provider, HttpGitHubProvider)` → its method. `isinstance(provider, GitLabProvider)` (import from `runners.github.providers.gitlab_provider`) → `async with provider._client() as client: resp = await client.put(f"/api/v4/projects/{provider._project_id}/issues/{as_issue_int(number, 'GitLab')}", json={"description": body})`, `raise_for_status()`, return `provider._parse_issue_data(resp.json())`. Anything else → `raise NotImplementedError(f"{provider.provider_type.value}: issue body update is not supported")`.
   - Add `update_issue_body` to `__all__` (`:80-88`).
   Tests in `tests/test_git_providers.py`: extend `FakeGitLab.handler` (`:94-101`) to record `PUT` requests in a new `puts` list and apply the sent `description` to `self.issue`; assert the URL raw path is `/api/v4/projects/acme%2Fwidgets/issues/<iid>` (the IID, not the row id) and the returned `IssueData.body`. Add the same for GitHub with an `httpx.MockTransport` (PATCH path and JSON body).
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_git_providers.py -q`
   Deps: none
   Traps: never edit `apps/backend/runners/**` (vendored, drift-gated by `.github/workflows/factory-github-drift.yml`). Do not add the method to the `IssueProvider` protocol (`:111-165`): the vendored providers must keep satisfying it and tests assert that. The GitLab test seam is `monkeypatch.setattr(GitLabProvider, "_client", ...)` (`tests/test_git_providers.py:106-124`), so the helper must go through `provider._client()`. `FakeGitLab` treats every non-POST as a GET today; keep `gets` meaning GET only.

4. `apps/backend/cfactory/github_sync.py` (new code after `_fetch_issue`, `:201-204`; docstring `:22-29`):
   - `class DescriptionNotSavedError(Exception)` with `code` and `message` attributes, same shape as `card_ops.StageRefusedError` (`card_ops.py:69-81`).
   - `def issue_sync_on(store, issue_ref, repository_id, *, settings=None, actor=SYSTEM_ACTOR, audit=None) -> bool`: `IssueRef.parse(issue_ref)` is `None` → `False`; else `sync_enabled(store.git_target_for(settings or get_settings(), repository_id=repository_id, project=ref.project, actor=actor, audit=audit))`.
   - `def maybe_push_description(store, card, description, *, settings=None, transport=None, actor=SYSTEM_ACTOR, audit=None) -> dict[str, Any] | None`:
     - `None` ("not a push event") when `card.is_investigation`, when `IssueRef.parse(card.issue_ref)` is `None`, or when `sync_enabled(store.git_target_for_card(card, settings, actor=actor, audit=audit))` is false.
     - `want = description or ""`, `expected = card.description or ""`.
     - Build the provider once (`_provider(ref.project, target, transport)`), `issue = run_sync(provider.fetch_issue(ref.number))`, `host = issue.body or ""`.
     - `host == want` → return `{"written": False, "description": issue.body or None}`.
     - `host != expected` → raise `DescriptionNotSavedError("description_conflict", "the issue body changed since this card last synced; sync the card and retry")`.
     - else `saved = run_sync(update_issue_body(provider, ref.number, want))`, return `{"written": True, "description": saved.body or None}`.
     - Any exception other than `DescriptionNotSavedError` from building the provider, the fetch or the write: `error_id = error_reference(logger, f"issue body update failed for {card.card_key}", exc)` and raise `DescriptionNotSavedError("description_not_saved", f"the issue body could not be saved (reference {error_id})") from None`. Same reasoning and `noqa: BLE001` as `sync_card` (`:315-331`).
     - Above the write, one comment: `# shortcut: no conditional update on GitHub/GitLab issues, an edit between the fetch and the write is overwritten; upgrade when a host offers If-Match.`
   - Update the module docstring's "card -> issue" bullet: there are now two writes, `create_issue` and the explicit, version-checked body update; a title edit is still not propagated.
   Tests in `tests/test_github_sync.py` (extend `FakeGitHub`: record `PATCH` in `patches`, apply the sent `body` to `self.issue`, keep `gets` GET-only; allow a per-method failure status so a failing PATCH can be simulated after a good GET): equal body → no PATCH; changed-on-host body → `description_conflict` and no PATCH; happy path → one PATCH with the body and the saved body returned; PATCH 500 → `description_not_saved` whose message matches `_REFERENCE_RE` and contains no host name; sync off or no `issue_ref` → `None` and no request.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_github_sync.py -q`; red evidence: run the new tests before writing the function and keep the failing output.
   Deps: 3
   Traps: this module never leaks exception text to a caller (CWE-209): only the reference id. Build the provider once — each `build_provider` call fetches the credential and writes an audit entry. `get_settings` is monkeypatched on `github_sync` in the tests, so resolve settings inside this module. Do not write `github_sync_error` on a refusal: the card must stay byte-identical. Do not use `updated_at`.

5. Wiring.
   - `apps/backend/cfactory/card_ops.py`: import `DescriptionNotSavedError`, `issue_sync_on`, `maybe_push_description` from `.github_sync` (`:44`). Add `_record_push(ctx, card_key, ok)` next to `_record_sync` (`:199-210`): `kind="push_card_description"`, `target_service="git_provider"`, `status_code` 200 or 0.
   - `create_card` (`:328-346`), first statement: if `data.description and data.issue_ref and issue_sync_on(store, data.issue_ref, data.repository_id, actor=ctx.actor, audit=ctx.audit)` → raise `DescriptionNotSavedError("description_conflict", "adopting an existing issue takes its body as the description; create the card without a description, then update it")`. Nothing else changes in create.
   - `update_card` (`:349-375`), after the investigation check and before `store.update` (`:371`): `fields = changes.model_dump(exclude_unset=True)`. When `"description" in fields`:
     - `new_ref = fields.get("issue_ref", card.issue_ref)`, `new_repo = fields.get("repository_id", card.repository_id)`. If `new_ref != card.issue_ref or new_repo != card.repository_id` (the link changes: set, re-point, clear or move): when `issue_sync_on(store, card.issue_ref, card.repository_id, ...)` or `issue_sync_on(store, new_ref, new_repo, ...)` is true → raise `description_conflict` (message: change the link and the description in separate calls). When both are false the update is local and proceeds without a push.
     - else (link unchanged) call `maybe_push_description(store, card, fields["description"], transport=transport, actor=ctx.actor, audit=ctx.audit)`; on `DescriptionNotSavedError` call `_record_push(ctx, card_key, ok=False)` and re-raise; on a dict result set `fields["description"] = result["description"]` and, only when `result["written"]`, call `_record_push(ctx, card_key, ok=True)`; on `None` leave `fields` as supplied.
     Then `store.update(card_key, fields)` and the rest unchanged. Do not wrap `store.update`: an error after a successful push propagates as it does today (D10).
   - `apps/backend/cfactory/routes_cards.py`: import the error from `.card_ops` (`:35`); in `create_card` (`:111-135`) and `update_card` (`:248-283`) add `except DescriptionNotSavedError as exc: raise HTTPException(status_code=HTTPStatus.CONFLICT, detail={"reason": exc.code, "message": exc.message}) from None` — the shape used at `:79-83`.
   - `apps/backend/cfactory/mcp.py`: import the error (`:68`) and add to `_TOOL_ERRORS` after the `StageRefusedError` row (`:1735`): `(DescriptionNotSavedError, lambda exc: {"error": exc.message, "reason": exc.code})`.
   Tests:
   - `tests/test_github_sync.py`: observe intake directly — `monkeypatch.setattr(card_ops, "maybe_dispatch", recorder)` and assert the recorder was or was not called, never infer it from the transport. Cases: linked card, `update_card` with a new description → one PATCH, returned card's description equals the saved body, exactly one `push_card_description` audit entry with `ok=True`, intake hook called; description equal to the host body → no PATCH and no `push_card_description` entry; explicit `description: null` on a linked card with a body → PATCH with `""`, returned description `None`; host body edited behind the card's back → raises `description_conflict`, no PATCH, `cards.get(key)` equals the card before the call (compare `model_dump()`), intake hook NOT called on a `ready` + `tier` card, one audit entry `ok=False`; a non-description field sent in the same refused call is not stored; PATCH failure → `description_not_saved`, card unchanged, intake hook not called, audit entry `ok=False`; `update_card` with `description` plus a new `issue_ref` → `description_conflict`, no request to either issue, no audit entry; `description` plus `issue_ref: null` on a linked card → `description_conflict`, no PATCH to the old issue; `description` plus a changed `repository_id` on a linked card → `description_conflict`, no PATCH; `store.update` made to raise after a successful PATCH (monkeypatch) → the error propagates, intake hook not called, no GET after the PATCH (the `_github` mirror did not run), the stored description is still the old one while `github.issue["body"]` is the new one, and a following `card_ops.sync_card_github` mirrors the new body onto the card (D10); `create_card` with `issue_ref` + description → raises and `cards.list()` is empty; the same create with sync off (re-patch `get_settings` as `test_sync_is_off_when_unconfigured` does, `:182`) stores the local description; REST `PATCH /api/cards/{key}` answers 409 with `detail.reason == "description_conflict"` and MCP `cfactory_update_card` answers the same `reason` (use the `client` fixture, `:114`).
   - `tests/test_git_providers.py`: a GitLab-linked card updated through `card_ops.update_card` sends one PUT with `description` and returns the saved body; a stale GitLab body is a conflict with no PUT.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_github_sync.py tests/test_git_providers.py tests/test_mcp_board_tools.py tests/test_board_parity.py -q`
   Deps: 2, 4
   Traps: one implementation for both transports — the logic lives in `card_ops`, the route and the MCP table only render. `ruff` forbids unused imports; `card_ops` must use what it imports. `tests/test_mcp_board_tools.py:236` pins that failed mutations on a missing card are not audited: follow D5 exactly — `ok=True` only for a real write, `ok=False` only for a refusal or failure raised by `maybe_push_description`, nothing for the no-op and nothing for D6. `store.delete` leaves a tombstone that hides an issue from import, so there is no create-then-delete rollback. `store.git_target_for` raises `GitResourceNotFoundError` for an unknown `repository_id`. MCP renders it (`mcp.py:1738-1740`); the REST card routes do not. That is today's behaviour — the same call already raises it from `_github` (`maybe_sync` → `git_target_for_card`) — and this plan does not add a REST handler; let it propagate. `CardStore.update` (`cards.py:931-952`) reports every `IntegrityError` as `DuplicateIssueRefError`, including an explicit `null` for a NOT NULL column such as `title`; that pre-existing mislabel is out of scope, D10 covers the outcome. Other teams are editing `card_ops.py` and `mcp.py` in this wave (#574, #575): keep the hunks small and do not reformat neighbours.

6. Docs.
   - `docs/guides/planning-board.md:96` (field table, `description`): replace "a local edit to a card that tracks an issue is overwritten on the next sync" with the new rule (written to the issue when the body is unchanged since the last sync, otherwise 409 `description_conflict`; it replaces the whole issue body). `:256` (`cfactory_update_card` row): add `description`. `:1104` (failure table): take `description` out of the silently-overwritten list and add a row for the conflict.
   - `docs/guides/github-card-sync.md:17-23` (ownership table): add a `description` row — owner GitHub; a board edit is pushed as an explicit, checked body update; conflict → refused.
   → verify by `git diff --stat docs/` and the pre-commit hooks on commit.
   Deps: 5
   Traps: plain statements, no new headings; these guides feed `mkdocs.yml`/techdocs, so do not rename anchors.

7. Verification run, no code unless a check fails:
   `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest -q` (whole suite), `apps/backend/.venv/bin/ruff check apps/backend tests` and `ruff format --check`, `PYTHONPATH=apps/backend apps/backend/.venv/bin/python scripts/dump_api_contract.py --check`. If the contract check reports a difference, regenerate with the script's write mode and commit `apps/frontend-web/src/api-contract.json` (and `openapi.yaml` only if a check names it) in the same commit, and say why under `## Deviations`.
   Deps: 1, 2, 3, 4, 5, 6
   Traps: the worktree has no `apps/backend/.venv`; symlink it from the main clone (`ln -sfn /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv <worktree>/apps/backend/.venv`) and do not commit the link. Never skip hooks. `gh` watch commands need `--interval 60`. A CI failure shared by every PR (base image CVE) is reported as blocked, not polled.

8. Merge `origin/dev` into the branch (scope extension, 2026-12-12). Dev rewrote `card_ops.py` for grants: `CardAccess`, `_checked_git`, `_prepare_card_patch`, issue-create attempts and the #627 rule that target lookups run before the card lock. Resolve the conflicts in `card_ops.py`, `git_providers.py`, `github_sync.py`, `routes_cards.py` and `tests/test_github_sync.py`. Keep every dev behaviour and authorization check, and every #585 decision (D1-D10).
   - In `update_card`, the description push (`_saved_description`) runs after `_prepare_card_patch` has authorized the patch and before `store.update`. It runs outside the card lock, like dev's target lookups. If the card changes between the push and the store update (`store.update(..., expected=current)` returns None), the call answers `description_conflict` and does not retry the push under the lock.
   - In `create_card`, keep dev's `access.require_project` and target checks before the adoption conflict check.
   → verify by the full backend suite (`PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q`), `scripts/dump_api_contract.py --check`, and ruff on the changed files.
   Deps: 7
   Traps: do not drop `_require_card_role`, `access.require_*` or `git_target_for_card` calls from dev. `DescriptionNotSavedError` stays re-exported from `card_ops`.

9. Bind issue-body writes to an authorized repository (diff review round 3 P1). `maybe_push_description` and `issue_sync_on` get the git target only through the store that `_checked_git(store, access)` returns. In grants mode they also go through `store.git_target_for_card(card, ...)` for the card as stored, so a caller who cannot resolve the card's repository or project gets a refusal before any provider call. Do not build a provider from a request-supplied repository.
   Tests in `tests/test_github_sync.py` or `tests/test_card_ops*.py`, grants mode:
     - a member of project A updating the description of a card linked to an issue in a repository they cannot resolve gets 403 or 404, and the provider transport records no request;
     - a member with access gets the write;
     - legacy tenant mode is unchanged.
   Red first: record the failing run.
   → verify by the step 8 commands.
   Deps: 8
   Traps: the repo-level authorization helpers are in `cfactory/access.py` and `cfactory/git_config.py` (dev); reuse them.

## Known limits (accepted, do not fix in this plan)

- No conditional update exists for GitHub or GitLab issues: an edit made on the host between the fetch and the write is overwritten. One-request window, marked with a `shortcut:` comment (step 4).
- Two concurrent CFactory calls on the same card (one writing the description, one re-linking it) are not serialized; `CardStore` has no lock to take. Worst case the old issue receives the body that was requested while the card was linked to it, and the `_github` mirror then overwrites the card's description with the new issue's body, so dispatch still uses the body of the issue the card tracks.
- `cfactory_move_card` and `cfactory_reprioritise_card` share `_tool_update_card` and the endpoint does not enforce a tool's `inputSchema`, so a raw call to either alias that names `description` behaves like `cfactory_update_card`. Same operation, same scope, same audit; that is how the aliases treat every other field today.
- An explicit `null` for a NOT NULL column (`title`) passes `CardUpdate` and fails in `CardStore.update` after the push; D10 defines the outcome.

## Post-merge

1. None on the cluster from this plan (no deploy, no Argo sync by agents). After the owner's normal release, RFactory#28 slice 2 can send `description` in create and update proposals.

## Tests

- `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_mcp_board_tools.py tests/test_github_sync.py tests/test_git_providers.py tests/test_board_parity.py -q` → all pass, new tests included.
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest -q` → no regression.
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python scripts/dump_api_contract.py --check` → no difference.

## Rollback

Revert the PR. No migration, no stored data changes shape, no configuration. Issue bodies already written stay as written; they are ordinary issue edits.

## Draft review

Codex plan review (`codex exec --sandbox read-only`, reviewer contract), two rounds, both ended NOT READY. Review output is advice; it approves nothing.

Round 1 (6 findings):

- F1 [blocker] CONFIRMED — upstream write without the human-click gate of `AGENTS.md:91-94` → answered by D9 (recorded exception, see round 2 F1).
- F2 [blocker] CONFIRMED — `description` combined with clearing `issue_ref` or changing `repository_id` could write to the old issue → fixed: D6 now refuses any link change together with `description`; tests added in step 5.
- F3 [blocker] CONFIRMED — host write precedes a local persistence failure (`title: null` → `IntegrityError`) → fixed: D10 defines the outcome and step 5 tests it; the mislabelled error is pre-existing and listed under Known limits.
- F4 REFUTED (the plan's own claim) — audit condition did not match the wiring → fixed: D5 and step 5 now state it exactly, with audit-count assertions.
- F5 REFUTED (the plan's own claim) — REST card routes do not render `GitResourceNotFoundError` → fixed: the trap now says so; the behaviour is pre-existing on the same call and stays out of scope.
- F6 CONFIRMED — tests did not cover the returned card on create, update-time adoption, `null` clear, or intake directly → fixed in steps 2 and 5.

Round 2 (4 findings):

- F1 [blocker] CONFIRMED — D9 still has no human confirmation reaching CFactory; reviewer accepts "an explicit exception in the spec" → recorded as an explicit exception in D9 and in the spec; **the owner should confirm it at PR review**.
- F2 [blocker] — concurrent re-link between load and write is not serialized → rejected as a blocker: no lock exists in `CardStore`, and the invariant (dispatch uses the tracked issue's body) still holds; D6's claim narrowed to one call and the race listed under Known limits.
- F3 CONFIRMED — the move/reprioritise aliases accept a raw `description` → rejected: same operation, scope and audit by existing design; listed under Known limits.
- F4 CONFIRMED — D10 test too weak → fixed: step 5 now asserts no mirror ran, the card kept the old description, and a later sync heals it.

The two-round cap was reached; no third review was run.

## Deviations

- Steps 3 and 4, review P1 (GitHub snapshot) — The body comparison and pull-request guard use the same GET response. The write helper accepts that response as an optional `snapshot`. Calls that supply only the issue number and body still fetch the issue and check the marker. A linked-card issue write sends one GET then one PATCH. A pull request with a proposed body edit sends one GET and returns `description_not_saved`. The D10 test also checks the new request sequence.
- Step 5, review P1 (shared exception) — Explicitly re-exported `DescriptionNotSavedError` from `card_ops`. The strict mypy check of both consumers verifies the export, and the existing REST/MCP conflict test covers their error responses.
- Steps 5 and 7, review P2 (sync tests) — Used `pytest.mark.usefixtures("intake")` at the four setup-only call sites. Ruff checks the fixture declarations, and the sync tests exercise the dispatch stub and card updates.
- All three review findings fit the approved design. None requires an owner decision.

Review verification

- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest tests/test_github_sync.py -q -k 'test_push_writes_the_body_and_returns_what_the_host_saved or test_push_refuses_a_pull_request_from_the_same_snapshot'` — Before the fix, exit 1, 2 failed and 46 deselected. The issue write sent GET, GET, PATCH and the PR refusal sent GET, GET. After the fix, exit 0, 2 passed and 46 deselected.
- `MYPYPATH=apps/backend apps/backend/.venv/bin/mypy --config-file standards/mypy.ini --ignore-missing-imports --follow-imports=silent apps/backend/cfactory/mcp.py apps/backend/cfactory/routes_cards.py` — Before the fix, exit 1, 4 errors across 2 files, including both `attr-defined` export errors. After the fix, exit 1, 2 errors in 1 file. Both are existing `dict` return annotations in `mcp.py` that also appear on `origin/dev`.
- `MYPYPATH=apps/backend apps/backend/.venv/bin/mypy --config-file standards/mypy.ini --ignore-missing-imports --follow-imports=silent --disable-error-code type-arg apps/backend/cfactory/mcp.py apps/backend/cfactory/routes_cards.py` — After the fix, exit 0, 0 errors across 2 files.
- `apps/backend/.venv/bin/ruff check apps/backend/cfactory/card_ops.py apps/backend/cfactory/git_providers.py apps/backend/cfactory/github_sync.py tests/test_github_sync.py` — Before the fix, exit 1, 5 violations (4 `ARG001`, 1 `PLR0913`). After the fix, exit 0, 0 violations across 4 files.
- `apps/backend/.venv/bin/ruff check apps/backend/cfactory/card_ops.py apps/backend/cfactory/git_providers.py apps/backend/cfactory/github_sync.py apps/backend/cfactory/mcp.py apps/backend/cfactory/routes_cards.py tests/test_git_providers.py tests/test_github_sync.py tests/test_mcp_board_tools.py` — Exit 1, 3 violations across 8 files. The same `S105` and two `ARG001` violations also appear on `origin/dev` when checking the two affected files via `ruff check --stdin-filename`.
- `apps/backend/.venv/bin/ruff format --check apps/backend/cfactory/card_ops.py apps/backend/cfactory/git_providers.py apps/backend/cfactory/github_sync.py tests/test_github_sync.py` — Exit 1 before and after the fixes. The 3 backend files are formatted. The 5 proposed line-wrap edits in `tests/test_github_sync.py` also appear in `git show HEAD:tests/test_github_sync.py | apps/backend/.venv/bin/ruff format --diff --stdin-filename tests/test_github_sync.py -` (exit 1).
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest tests/test_github_sync.py tests/test_git_providers.py tests/test_mcp_board_tools.py tests/test_board_parity.py -q` — Exit 0, 146 passed.
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q` — Exit 1, 1667 passed, 1 skipped, 2 failed in `tests/test_ratchet_foreign_errors.py`. The subprocess used the system `mypy`, which could not load the `pydantic.mypy` plugin.
- `PATH="$PWD/apps/backend/.venv/bin:$PATH" PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest tests/test_ratchet_foreign_errors.py -q` — Exit 0, 3 passed, including both failures from the full run.
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python scripts/dump_api_contract.py --check` — Exit 0, API contract current.

- Steps 8-9 (2026-12-12): `origin/dev` merged (merge commit 961a7c3). The description push runs after `_prepare_card_patch`, outside the card lock. A concurrent change after a push the host saw answers `description_conflict`, and the message says the body was already written. A change after no push (sync off or an unlinked card) uses dev's locked fallback. A concurrent delete raises `CardNotFoundError`.

## Evidence

- 9 red: `PYTHONPATH=apps/backend <venv>/python -m pytest -q -p no:cacheprovider 'tests/test_github_sync.py::test_description_repository_authorization[denied-done]'` with an unchecked store → exit 1, `Failed: unchecked fixture lookup reached the provider boundary` (Codex run eac89392)
- 9: same command with the checked lookup → 1 passed
- 8: `pytest -q --ignore=tests/test_card_lifecycle_model.py` → 1820 passed, 1 skipped; `scripts/dump_api_contract.py --check` → up to date; ruff clean on the changed files

- Step 4 red (tests written before the function), `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_github_sync.py -q`:
  `ImportError: cannot import name 'DescriptionNotSavedError' from 'cfactory.github_sync'` → `1 error during collection`. Green after the function: `34 passed`.

## Review triage

- codex r1: not obtained (the plan review ran before the triage format was used; its findings are in the plan revision commits)
- codex r2: 1 finding
- codex r2 F1 [blocker] issue-body writes are not bound to an authorized repository => fixed (plan step 9, merge commit 961a7c3)
- claude-diff r1: 6 findings
- claude-diff r1 F1 the step 9 regression test was already refused by dev's own lookup, so it did not test step 9 => fixed (grants `denied-done` case, red with an unchecked store)
- claude-diff r1 F2 no red run recorded for step 9 => fixed (Evidence `9 red:`)
- claude-diff r1 F3 sync-off and unlinked cards refused under concurrency against D8 => fixed (the locked fallback when no push happened)
- claude-diff r1 F4 a concurrent delete answered conflict, and the conflict after a write did not say the body was saved => fixed (`CardNotFoundError`, clearer message)
- claude-diff r1 F5 retarget lookups skipped actor and audit => fixed (`ctx` threaded to `issue_sync_on`)
- claude-diff r1 F6 the plan's coders names agy for steps 8-9 but Codex did them => rejected: a handoff fallback goes in the PR, not the plan (agy failed with denied_actions)
- claude-diff r2: 2 findings
- claude-diff r2 F1 the locked fallback can run an `issue_sync_on` lookup under the card lock, and does so in tenant mode too => rejected: only on the concurrent-change fallback, which #627's plan exempts; dev's fallback already looks up there
- claude-diff r2 F2 the fallback refusal "the card now tracks a synced issue" has no test => rejected: it uses the same `issue_sync_on` predicate as the tested pre-push path; a concurrent link test adds little

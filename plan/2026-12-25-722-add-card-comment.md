---
status: approved
issue: 722
spec: spec/2026-12-25-722-add-card-comment.md
tiers:
  1: "heavy - security: new write to a git host with the tenant credential, send at most once"
  2: "heavy - security: tenant, repository and issue checks, unclear-result reporting, audit"
  3: "heavy - security: exposes the write on MCP and REST with scope checks"
  4: "light - guide and openapi text"
reviewers:
  - agy (diff)   # independent check of the single send and the refusals; Codex is out of quota until 2026-12-27
files:
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/github_sync.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/routes_cards.py
  - apps/frontend-web/src/api-contract.json   # generated
  - openapi.yaml
  - docs/guides/github-card-sync.md
  - docs/guides/planning-board.md
  - tests/test_card_comments.py
  - tests/test_git_providers.py
  - tests/test_mcp.py
  - tests/test_board_parity.py
  - tests/test_card_access.py
  - tests/test_investigation_guards.py
  - intent/2026-12-25-722-add-card-comment.md
  - spec/2026-12-25-722-add-card-comment.md
  - plan/2026-12-25-722-add-card-comment.md
dependencies: []
---

# Plan: cfactory_add_card_comment (#722)

Drafted before the intent and spec were approved; approve those first.

Branch `feat/722-add-card-comment`, PR to `dev`, commits with `git commit -s`.
The PR says `Refs #722` while O6 is open. No `coders:`: the steps are sequential.

Decisions (from the spec): input `{repository_id, card_key, issue_ref, body
1..2000}`, all required; success `{outcome:"posted", card_key, issue_ref,
comment_id}`; definite failure is `{"error"}` over MCP and 422 over REST; an
unclear result is HTTP 502, which over MCP becomes a JSON-RPC error, with text
saying the comment may have been posted; one POST, never retried; GitHub and
GitLab only; no idempotency key; no mention filtering; no body in the audit row.

Rules for every step: do not edit `runners/`, `card_intake.py`, `cards.py`,
`models.py` or `status_taxonomy.py`; no emojis; changed files must not gain
ruff or `mypy --strict` violations; host error text never reaches a caller (use
`error_reference`).

Test command (no venv in the worktree; do not install one):
`PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest <files> -q`

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 one POST of the exact text, `posted` with id | tests of steps 1 and 3 | pre-merge |
| O2 refusals send nothing | refusal tests of step 2 | pre-merge |
| O3 unclear says may have been posted, no retry | tests of steps 2 and 3 | pre-merge |
| O4 attempted sends audited without text | audit assertions of step 2 | pre-merge |
| O5 write scope, REST twin alike | parity, access and scope tests of step 3 | pre-merge |
| O6 RFactory's spoken comment reaches the issue | live check after both deploys, owner's OK | post-merge |

## Steps

1. `apps/backend/cfactory/git_providers.py`, next to `update_issue_body` (line
   1047): `async def add_issue_comment(provider, number, body) -> int`, added to
   `__all__`. `HttpGitHubProvider`: `provider._client()`, POST
   `/repos/{provider.repo}/issues/{as_issue_int(number, 'GitHub')}/comments`,
   json `{"body": body}`. `GitLabProvider`: `provider._client()`, POST
   `/api/v4/projects/{provider._project_id}/issues/{as_issue_int(number,
   'GitLab')}/notes`, same json. Both `raise_for_status()`; return `id` if it is
   an int, else raise `ValueError` (also for non-JSON). Anything else raises
   `NotImplementedError`. Never call the providers' `add_comment`.
   Red test (`tests/test_git_providers.py`): for each host exactly one request,
   that path, exact body (with newlines and `<x>`); GitLab never touches
   `merge_requests`; a 500 and a 201 without id raise after one request; Azure
   DevOps raises `NotImplementedError` with no request. `build_provider` passes
   no transport to GitLab: stub `_client` with a `MockTransport` client.
   Deps: none.
   Traps: `_client` and `_project_id` are private; follow `update_issue_body`.
2. `apps/backend/cfactory/github_sync.py` (beside `apply_issue_state`, line 385):
   `CommentRefusedError(message, status_code: int | None = None)`,
   `CommentUncertainError`, and `post_issue_comment(ref, body, target,
   transport) -> int`. In order: refuse unless `target.work_item_side.provider`
   is `github` or `gitlab` (name the provider); refuse unless
   `sync_enabled(target)`; on GitLab refuse a body with any line whose
   `lstrip()` starts with `/`. Then, inside one try that turns any exception
   into a refusal: `_provider(ref.project, target, transport)`, and for GitHub
   `run_sync(provider.fetch_issue(ref.number))`, refusing when `"pull_request"
   in issue.raw_data`. Then `run_sync(add_issue_comment(...))`: an
   `httpx.HTTPStatusError` with `400 <= status < 500` and status not in
   `_UNCERTAIN_CREATE_STATUSES` (line 104) raises `CommentRefusedError(...,
   status)`; any other exception raises `CommentUncertainError`.
   `apps/backend/cfactory/card_ops.py` (beside `card_comments`, line 468):
   `add_card_comment(store, ctx, card_key, *, repository_id, issue_ref, body,
   transport, access=TENANT_ACCESS)`. In order:
   - `body` is a `str`, `body.strip()` non-empty, `len(body) <= 2000`;
   - `card = visible_card(store, card_key, access, "member")`;
   - investigation card: raise `InvestigationCardError` as `sync_card_github`
     does (near line 920);
   - `card.issue_ref` set and `== issue_ref`;
   - `card_scope.effective_repository_id(store, card) == repository_id`;
   - `ref = IssueRef.parse(card.issue_ref)`; `target = _checked_git(store,
     access).git_target_for_card(card, actor=ctx.actor, audit=ctx.audit)`;
     refuse if `ref` is None or `ref.project` not in
     `(side.project, side.import_project)` of `target.work_item_side`. The
     MCP path skips `_authorized_target`, so this check is not redundant;
     a failure to resolve the target is also a refusal (let `HTTPException`
     pass through);
   - `post_issue_comment(ref, body, target, transport)`.
   Refusals raise `CommentRefusedError`. Audit every attempted POST with
   `ctx.audit.record` directly (`_record` always says ok): kind
   `add_card_comment`, `correlation_key=card_key`, `target_service=_SELF`,
   `endpoint=f"{ctx.endpoint}/{card_key}"`; success 201 ok=True; refusal with a
   `status_code` that status ok=False; unclear 502 ok=False. Unclear is then
   raised as `HTTPException(502, "The comment may have been posted. Check the
   issue before trying again. (reference <id>)")`. Return the success dict.
   This audit write comes after the POST, so wrap it in `try/except` and log
   a failure: it must not replace `posted`, the refusal or the 502 with an
   internal error that reads as "not sent".
   Red test (`tests/test_card_comments.py`; extend the `Host` fake to serve a
   single issue GET and record comment POSTs): posted once with exact body; each
   refusal in the spec, asserting no POST (including another tenant's card,
   pinned card whose ref names another project, wrong `repository_id`,
   unsupported provider, blank and 2001-character body); 404 is a refusal; 500,
   429, timeout and 201 without id are unclear, one POST each; audit rows match
   and carry no body; a raising audit store still answers `posted` after one
   POST. Also one success for a card whose ref is in an `import_project` that
   differs from `project`. `build_provider` passes no transport to GitLab, so
   monkeypatch `GitLabProvider._client` to the `Host` `MockTransport`; with it,
   one GitLab success through the operation (nested group project, a `/`
   mid-line, one POST to the issue notes path) and the quick-action refusal.
   Deps: 1.
   Traps: `cards.py` is off limits and not needed. A refusal message must never
   be the string `Internal error`.
3. `apps/backend/cfactory/mcp.py`: tool `cfactory_add_card_comment` in
   `MCP_TOOLS` beside `cfactory_card_comments` (line 338), four required
   properties, `body` maxLength 2000, description saying it posts publicly to
   the issue, once, and must not be called again after an error without checking
   the issue; `TOOL_SCOPES` (line 1268) `WRITE`; handler `_tool_add_card_comment`
   (use `_repository_id`, pass `ctx.access` and `ctx.transport`) and its
   `_TOOL_HANDLERS` entry; `CommentRefusedError` in `_TOOL_ERRORS` as
   `{"error": str(exc)}`; add the name to `_THREADED_NAMES` (line 2214, the
   call blocks). Do not add it to the catalog or org-admin sets.
   `apps/backend/cfactory/routes_cards.py`: `POST
   /api/cards/{card_key}/comments`, dependencies as `sync_card_github` (line
   426: `authorized_cards_store`, `require_scope("write")`, `card_access_dep`,
   `identity_dep`), strict body model `{repository_id: StrictInt, issue_ref:
   StrictStr, body: StrictStr}`; 404 unknown card, 409 investigation, 422
   refusal, 502 passes through.
   Then regenerate `apps/frontend-web/src/api-contract.json` with
   `PYTHONPATH=apps/backend
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/python
   scripts/dump_api_contract.py`; the diff is only the new POST.
   Red tests: tool name in `tests/test_mcp.py` (line 108); `BoardOperation` in
   `tests/test_board_parity.py` (line 71); route with a valid body in
   `_CARD_ROUTES` of `tests/test_card_access.py` (line 458); both lists near
   line 174 of `tests/test_investigation_guards.py`; in
   `tests/test_card_comments.py` MCP and REST success, read-only key refused
   on REST (over MCP an unknown tool already needs write; the parity test
   proves the MCP scope), MCP refusal is a result with `error`, MCP unclear is a JSON-RPC `error`
   with "may have been posted". In `tests/test_card_access.py`
   `test_card_roles_and_explicit_project_assignment` (line 575), a viewer
   posting a valid comment on the `visible` card gets 403 and
   `env.other_requests == []`.
   Deps: 2.
4. `openapi.yaml` (path at line 1184): add `post` with the body, 200, 404, 409,
   422, 502. `docs/guides/github-card-sync.md`, "Issue comments" (line 553): a
   "Adding one" subsection with the user story, the four inputs, GitHub and
   GitLab only, refusals, the unclear answer, what happens with sync not
   configured, and that the card shows it after the next import.
   `docs/guides/planning-board.md`: the POST row in the card route table (after
   line 174) and a `cfactory_add_card_comment` (write) row in the MCP tool
   table (line 253 onward).
   → `python -c 'import yaml;yaml.safe_load(open("openapi.yaml"))'` passes.
   Deps: 3.

## Post-merge

1. After promotion to `main` and deploy (owner's decision), with the owner's OK,
   post one test comment through RFactory and confirm it appears once.
2. RFactory #217: its draft precondition expects `{"error":"Internal error"}`
   for an unclear result; change it to "a JSON-RPC error" (no code change
   there: a thrown call is already "uncertain").

## Tests

The test command above with `tests/test_card_comments.py
tests/test_git_providers.py tests/test_mcp.py tests/test_board_parity.py
tests/test_card_access.py tests/test_investigation_guards.py`; all pass.
`scripts/dump_api_contract.py --check` passes.

## Rollback

Revert the PR. No data or schema change; RFactory sends nothing when the tool
is absent. Posted comments stay on their issues.

## Deviations

None yet.

## Evidence

## Review triage

| Round | Finding | Outcome |
|---|---|---|
| claude-correct r1 | low: line 751 of planning-board.md is the git-config table, not the card routes | Fixed: step 4 names the card route and MCP tool tables |
| claude-secure r1 | low: a failing audit write after the POST reads as "not sent" | Fixed: step 2 guards the write and tests it; spec "Audit" says so |
| claude-lean r1 | medium: no test of the project role on the new write | Fixed: step 3 viewer-gets-403 case |
| claude-lean r1 | medium: GitLab requests never reach the fake in step 2 | Fixed: step 2 stubs `_client`, adds a GitLab success and uses the stub for the quick-action refusal |
| claude-lean r1 | low: `import_project` acceptance untested | Fixed: step 2 success case |
| claude-lean r1 | low: MCP read-key refusal passes without the change | Fixed: step 3 asserts it on REST; parity covers MCP scope |

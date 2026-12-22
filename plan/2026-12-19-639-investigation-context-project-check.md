---
status: approved
issue: 639
spec: spec/2026-12-19-639-investigation-context-project-check.md
tiers:
  1: "heavy — authorization: what a grants-mode person reads about a hidden project's repository"
reviewers:
  - claude (plan) # Claude-only wave (owner, 2026-12-19); the step is heavy
  - claude (diff) # Claude-only wave: a fresh Claude agent given only the plan, the diff and the reviewer contract
files:
  - apps/backend/cfactory/investigations.py
  - apps/backend/cfactory/routes_investigations.py
  - apps/backend/cfactory/mcp.py
  - tests/test_investigations_mcp.py
  - tests/test_investigations_context.py
  - plan/2026-12-19-639-investigation-context-project-check.md
dependencies: []
---

# Plan: the investigation context route respects project visibility

`GET /api/investigations/context` reads a repository's path, default branch, head SHA and test
command, and makes a provider request with the tenant credential, without any project check. In
grants mode it must treat a repository whose project the caller cannot see as unknown.

Approved decisions (spec D1-D5), all that is needed to implement:

- `investigations.context` gains keyword-only `access: CardAccess = TENANT_ACCESS`. After
  `_repository(...)` and before `_head(...)` it raises `InvestigationError(404, "no_repository")`
  when `not access.project_visible(row.aifactory_project_id)`: the same two lines `create_card`
  has at `investigations.py:155-156`. One check covers an explicit `repository_id` and the
  fallback to the tenant default; placed before `_head`, no provider request or credential read
  happens for a hidden repository.
- The route `investigation_context` takes `access: Annotated[CardAccess, Depends(card_access_dep)]`
  and passes `access=access`. `viewer` is enough; no `require_project`.
- A repository without `aifactory_project_id` is hidden from a grants-mode non-admin, as in
  `create_card`.
- The MCP tool (`mcp.py:1723`) passes `access=ctx.access` (deviation D1, below). No other caller of `context` exists.
- Claude implements (no `coders:`); the manager does the one step.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 In grants mode the context route answers 404 no_repository for a hidden repository, by id or through the tenant default, with no provider request | test_context_hides_a_repository_of_a_hidden_project and test_context_hides_a_hidden_default in tests/test_investigations_context.py, red before the fix | pre-merge |
| O2 A grants-mode caller with a role on the project, and an org admin, get the same 200 answer as today | test_context_visible_project_and_org_admin in tests/test_investigations_context.py | pre-merge |
| O3 Tenant mode is unchanged; an MCP grants-mode caller gets the same 404 (D1) | existing tests pass unchanged; test_context_hides_a_repository_of_a_hidden_project in tests/test_investigations_mcp.py | pre-merge |
| O4 A repository without `aifactory_project_id` is hidden from a grants non-admin | test_context_hides_a_repository_without_a_project | pre-merge |

## Steps

1. Tests first, then the fix.
   - `tests/test_investigations_context.py`: add three tests. Build the app with the file's
     `_app(...)` helper and set
     `app.dependency_overrides[card_access_dep] = lambda: CardAccess(mode="grants", roles=...)`
     (import both from `cfactory.access`). The `repo_id` fixture is `acme/widgets` on project
     `proj-1`; add a second repository on `proj-2` through `store.create_repository`.
     - `test_context_hides_a_repository_of_a_hidden_project`: roles `{"proj-1": "viewer"}`,
       `?repository_id=<proj-2 repo>` → 404, detail reason `no_repository`, and
       `gh.requests == []`.
     - `test_context_hides_a_hidden_default`: roles `{"proj-2": "viewer"}`, the tenant default is
       the `proj-1` repository, no `repository_id` → 404 `no_repository`, `gh.requests == []`.
     - `test_context_visible_project_and_org_admin`: roles `{"proj-1": "viewer"}` on the `proj-1`
       repository → 200 with `repository_id`, `repo`, `default_branch`, `sha`; and
       `CardAccess(mode="grants", org_admin=True)` on the `proj-2` repository → 200.
     Run them before the fix and record the failure (200 where 404 is expected) as the red line.
   - `apps/backend/cfactory/investigations.py:122-131` `context`: add `*, access: CardAccess =
     TENANT_ACCESS` and the visibility check between `_repository` and `_head`.
   - `apps/backend/cfactory/routes_investigations.py:75-91` `investigation_context`: add the
     `access` dependency parameter and pass `access=access`.
   → verify by
   `PYTHONPATH=apps/backend <venv>/bin/pytest -q tests/test_investigations_context.py tests/test_investigations_mcp.py tests/test_card_access.py`
   (all pass), then the whole suite with `just test`, and `ruff check` / `ruff format --check` on
   the three files.
   Deps: none
   Traps: the worktree has no `apps/backend/.venv`; use the main clone's interpreter with
   `PYTHONPATH` pointing at the worktree's `apps/backend`, never edit the main clone. CodeQL
   flags an `assert` whose expression has a side effect: assign the response first, then assert.
   The mypy ratchet rejects `Card.model_construct(kw=...)` (use `**dict`). Keep the check before
   `_head`: `_head` reads the credential and calls the provider. Do not add `require_project`.
   Skills: none

## Post-merge

None. No deploy is part of this plan.

## Tests

- `pytest -q tests/test_investigations_context.py` → the three new tests and every existing test pass.
- `pytest -q tests/test_investigations_mcp.py tests/test_card_access.py` → pass, unchanged.
- `just test` → the whole backend suite passes.

## Rollback

Revert the merge commit. No data, schema or config changes.

## Deviations

- D1 (plan review, HIGH): MCP builds a grants-mode `CardAccess` for catalog tools, so leaving
  `cfactory_investigation_context` on `TENANT_ACCESS` would leak the same data on a second surface.
  Added the tool to `_PROJECT_CATALOG_TOOLS` and passed `access=ctx.access` at `mcp.py` (spec D5
  overridden: MCP is not key-only for this tool). Added one MCP test.
- D2 (behaviour change): with `oidc_issuer` set, a COCKPIT-scope key with no verified ID token now
  gets 401 on `/api/investigations/context`, as on the other access-gated routes (`access.py:68-74`).
- Follow-up, not done here: `cfactory_create_investigation_card` over MCP also passes no `access`
  (predates this change).

## Evidence

## Review triage

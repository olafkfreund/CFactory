---
status: approved
issue: 639
intent: intent/2026-12-19-639-investigation-context-project-check.md
---

# Spec: the investigation context route respects project visibility

## Design

- **D1.** `investigations.context` (`apps/backend/cfactory/investigations.py:122`) gains a
  keyword-only `access: CardAccess = TENANT_ACCESS`, as `create_card` has. Right after
  `_repository(store, repository_id, fallback=True)` and before `_head`, it raises
  `InvestigationError(404, "no_repository")` when
  `not access.project_visible(row.aifactory_project_id)`. This is the check at
  `investigations.py:155`. Because it sits after `_repository`, it covers the fallback to the
  tenant default repository as well as an explicit `repository_id`. Because it sits before
  `_head`, a hidden repository causes no provider request and no credential read.
- **D2.** The route `investigation_context` (`routes_investigations.py:75`) takes
  `access: Annotated[CardAccess, Depends(card_access_dep)]` (both names are already imported)
  and passes `access=access`.
- **D3.** A repository with no `aifactory_project_id` is hidden from a grants-mode caller who
  is not an org admin (`CardAccess._allows` with `None`). That is what `create_card` does, and
  such a repository already answers 409 `no_aifactory_project` later, so nothing usable is lost.
- **D4.** No role above `viewer` is needed: the route only reads. Supersedes the exception for
  this route in D4 of `spec/2026-12-07-575-project-team-authz.md`.
- **D5.** The MCP tool `cfactory_investigation_context` (`mcp.py:1723`) is not changed: no MCP
  investigation tool passes an access today, and the #575 spec treats MCP as key-only tenant mode.

## Alternatives rejected

- Check in the route only: the fallback default repository is resolved inside `context`, so the
  route cannot see which project it belongs to without resolving twice.
- 403 for a hidden repository: tells the caller the id exists. `create_card` and the repository
  list answer as if it did not.
- Pass `ctx.access` through every MCP investigation tool: a wider change than this issue; it
  needs its own decision on whether MCP can run in grants mode.

## Risks

- A caller that omits `repository_id`, for a person who cannot see the tenant default
  repository's project, now gets 404 `no_repository` where it got 200. That is the intended
  result, and the same answer as a tenant with no default. No file under `apps/` other than the
  backend calls this route (grep for `investigations/context`), so no UI path changes.
- `card_access_dep` adds a grants lookup to the route in grants mode (503 when the authorization
  service is down), as on every other investigation route.

## Verification

- O1: new tests in `tests/test_investigations_context.py`: grants-mode caller, hidden repository
  by id and hidden tenant default each answer 404 `no_repository`, and the GitHub mock transport
  records no request. Red before the fix (200).
- O2: same file: viewer on the repository's project, and an org admin, get 200 with the same body
  as tenant mode.
- O3: the existing tests in `tests/test_investigations_context.py` and
  `tests/test_investigations_mcp.py` pass unchanged.

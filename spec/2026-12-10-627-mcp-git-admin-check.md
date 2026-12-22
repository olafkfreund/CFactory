---
status: approved
issue: 627
intent: intent/2026-12-10-627-mcp-git-admin-check.md
---

# Spec: MCP git configuration tools require org admin, as REST does

## Design

In `apps/backend/cfactory/mcp.py`, add a set `_ORG_ADMIN_TOOLS` next to `_PROJECT_CATALOG_TOOLS`, holding the 16 mutating git tools:

- `cfactory_set_git_config`, `cfactory_verify_git_config`
- `cfactory_set_git_credential`, `cfactory_delete_git_credential`
- `cfactory_create_git_connection`, `cfactory_update_git_connection`, `cfactory_delete_git_connection`, `cfactory_verify_git_connection`
- `cfactory_set_git_connection_credential`, `cfactory_delete_git_connection_credential`
- `cfactory_start_git_install`, `cfactory_delete_git_install`
- `cfactory_create_git_repository`, `cfactory_update_git_repository`, `cfactory_delete_git_repository`, `cfactory_set_default_git_repository`

In the `tools/call` branch, replace the `import_toggle` test with `admin_tool = tool_name in _ORG_ADMIN_TOOLS`. Where `import_toggle` is used today (resolve access through `_catalog_access`, then `access.require_org_admin()`), use `admin_tool`. `import_enabled` on `update_git_repository` is covered because the whole tool is now admin-only.

`require_org_admin` already passes in tenant mode, so non-grants deployments see no change.

## Alternatives rejected

- Field-by-field checks inside each handler: REST guards the whole route, so a per-tool guard is the exact match and one place.
- A new MCP token scope: callers' tokens would need reissuing; grants already carry `org_admin`.

## Risks

- An MCP client that today configures git with a non-admin person's identity in grants mode starts getting 403. That is the intended fix; REST already refuses it.
- A tool added later is not in the set: a test asserts the set equals the mutating git tools in `TOOL_SCOPES` (every `cfactory_*git*` tool with WRITE scope), so a new one fails the test until it is classified.

## Verification

- O1: in `tests/test_card_access.py`, a test parametrized over all 16 tools calls each as a non-admin person in grants mode and asserts the JSON-RPC error `Org admin required` with status 403, and that the store is unchanged for at least `update_git_repository` (`aifactory_project_id`) and `create_git_repository`.
- O2: the existing owner path in `test_import_toggle_requires_org_admin_in_grants_mode` and the existing MCP git tests in tenant mode pass unchanged.
- O3: a non-admin call to each read tool succeeds; the set-equality test above.

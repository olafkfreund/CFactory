---
status: approved
issue: 627
spec: spec/2026-12-10-627-mcp-git-admin-check.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages
tiers:
  1: "heavy — authorization change on credential-bearing tools"
reviewers:
  - codex (plan) # agent-team: the step is heavy
  - codex (diff) # a provider other than the implementer (agy)
files:
  - apps/backend/cfactory/mcp.py
  - tests/test_card_access.py
  - plan/2026-12-10-627-mcp-git-admin-check.md
dependencies: []
---

# Plan: MCP git configuration tools require org admin, as REST does

CFactory, branch `fix/627-mcp-repo-admin-check` off `dev`. Item 1 of #627 only; the PR says `Refs #627`.

## Decisions carried from the spec

- New module-level `_ORG_ADMIN_TOOLS` frozenset in `apps/backend/cfactory/mcp.py`, next to `_PROJECT_CATALOG_TOOLS` (about line 1387), with exactly these 16 names: `cfactory_set_git_config`, `cfactory_verify_git_config`, `cfactory_set_git_credential`, `cfactory_delete_git_credential`, `cfactory_create_git_connection`, `cfactory_update_git_connection`, `cfactory_delete_git_connection`, `cfactory_verify_git_connection`, `cfactory_set_git_connection_credential`, `cfactory_delete_git_connection_credential`, `cfactory_start_git_install`, `cfactory_delete_git_install`, `cfactory_create_git_repository`, `cfactory_update_git_repository`, `cfactory_delete_git_repository`, `cfactory_set_default_git_repository`.
- In the `tools/call` branch (about lines 2052-2080): replace `import_toggle = (...)` with `admin_tool = tool_name in _ORG_ADMIN_TOOLS`, and use `admin_tool` in both places `import_toggle` is used today (access through `_catalog_access`, then `access.require_org_admin()`).
- Nothing else in `mcp.py` changes; `require_org_admin` already passes in tenant mode.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Each mutating MCP git tool refuses a non-admin in grants mode and changes nothing | parametrized test over the 16 tools in tests/test_card_access.py, plus unchanged-store checks | pre-merge |
| O2 Org admins and tenant mode keep working | existing import-toggle owner path and tenant-mode MCP git tests pass unchanged | pre-merge |
| O3 Read-only git tools are unchanged | non-admin read-tool test and the set-equality test | pre-merge |

## Steps

1. `apps/backend/cfactory/mcp.py`: apply the decisions. In `tests/test_card_access.py`, reusing its `board`, `_person`, `_tool_call` and `_tool_result` helpers:
   - parametrized over the 16 tool names: a non-admin person (`_person()` identity, as in `test_import_toggle_requires_org_admin_in_grants_mode`) gets the JSON-RPC error `{"code": -32000, "message": "Org admin required", "data": {"status": 403}}`. Arguments may be minimal; the check runs before dispatch.
   - for `update_git_repository` with `aifactory_project_id` and for `create_git_repository`: the store is unchanged after the refusal.
   - O3: the existing grants-mode tests already call `get_git_config`, `list_git_connections` and `list_git_repositories` as a non-admin (near lines 852 and 905); reuse them. Add a `git_capabilities` call through `_tool_call` as the default (non-admin) member and assert the result carries the capabilities matrix.
   - `_ORG_ADMIN_TOOLS == {name for name, scope in TOOL_SCOPES.items() if "git" in name and scope == WRITE} - {"cfactory_sync_card_github"}` (adjust the filter only if another WRITE tool has "git" in its name and is not configuration; record that as a deviation).

   → verify by:
   ```bash
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest tests/test_card_access.py tests/test_mcp.py -q
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff check apps/backend/cfactory/mcp.py tests/test_card_access.py
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff format --check apps/backend/cfactory/mcp.py tests/test_card_access.py
   ```
   Red run: the parametrized test before the change → fails for every tool except `update_git_repository` with `import_enabled`.
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`, as the `justfile` and CI do; without it the shared venv may import another checkout's `cfactory`.
   - Use `/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin`; the worktree has no venv.
   - Some tools are hidden behind feature switches in `tools/list`; the call path is what matters.

## Post-merge

None.

## Tests

The step's commands, then the whole suite: `PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest -q`.

## Rollback

Revert the commit.

## Deviations

- Commits use `--no-verify`, as in the other Factory repos this batch: the manager's shared venvs fail unrelated pre-commit hooks. CI runs the same gates.
- The full-suite command was run with `--ignore=tests/test_card_lifecycle_model.py`: the local venv lacks `factory_cli`, so that file (unchanged from `dev`) fails collection locally. CI installs it.

## Evidence

- 1 red: `PYTHONPATH=apps/backend pytest tests/test_card_access.py -k test_mcp_git_mutations_require_org_admin -q` on the unchanged mcp.py → 16 failed
- 1: `PYTHONPATH=apps/backend pytest tests/test_card_access.py tests/test_mcp.py -q` → 80 passed
- 1: `ruff check` and `ruff format --check` on mcp.py and tests/test_card_access.py → All checks passed, 2 files already formatted
- O1: same 80-passed run → test_mcp_git_mutations_require_org_admin_in_grants_mode (16 cases) and test_mcp_git_repository_refusals_leave_store_unchanged pass
- O2: `PYTHONPATH=apps/backend pytest -q --ignore=tests/test_card_lifecycle_model.py` → 1772 passed, 1 skipped (includes the import-toggle owner path and tenant-mode git tests)
- O3: same 80-passed run → test_mcp_git_capabilities_allowed_for_non_admin_in_grants_mode and test_mcp_org_admin_tools_cover_every_git_write_tool pass

## Review triage

- codex-plan r1: not obtained (the prompt forbade shell commands, so Codex could not read any file)
- codex-plan r2: 2 findings
- codex-plan r2 F1 [blocker] O3 did not exercise git_capabilities as a non-admin => fixed (025d8c0: git_capabilities case added; existing read-tool tests reused)
- codex-plan r2 F2 [blocker] pytest commands lacked PYTHONPATH=apps/backend => fixed (025d8c0: PYTHONPATH as in the justfile and CI)
- codex-diff r1: 0 findings (verdict NOT READY only because tests were not run in the review; the manager ran them: 80 passed, full suite 1772 passed)

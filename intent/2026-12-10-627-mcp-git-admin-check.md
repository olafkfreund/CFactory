---
status: approved
issue: 627
author: olafkfreund
---

# Intent: MCP git configuration tools require org admin, as REST does

## Problem

In grants mode every REST route that changes tenant git configuration requires an org admin (`org_admin_dep` in `apps/backend/cfactory/routes_git_config.py`: git config, credentials, connections, installs, repositories, default repository; 16 routes). The MCP tools that do the same things (`apps/backend/cfactory/mcp.py`) check org admin only when `cfactory_update_git_repository` changes `import_enabled`. Any caller with an MCP WRITE token can change, for example, a repository's `aifactory_project_id`, or replace a git credential, without being an org admin. Item 1 of #627, from the #574 PR A diff review.

## Proposed outcome

- **O1.** In grants mode, each MCP tool that changes tenant git configuration answers "Org admin required" (403) to a caller who is not an org admin, and changes nothing.
- **O2.** An org admin, and every caller in tenant (non-grants) mode, can use these tools as today.
- **O3.** The read-only git tools (`get_git_config`, `git_capabilities`, `list_git_connections`, `list_git_repositories`) behave as today.

## Affected users and systems

CFactory MCP clients (Claude Code, Codex, agy) that configure git for a tenant.

## Constraints

- The decision is that MCP matches REST tool by tool: the 16 mutating git tools map one to one to the 16 admin-only REST routes.
- Item 2 of #627 (work under the card row lock) is out of scope; the issue stays open for it.

## Open questions

None.

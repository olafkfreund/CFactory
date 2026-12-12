---
status: approved
issue: 623
author: olafkfreund
---

# Intent: project names and slugs respect project visibility

## Problem

Since #575, card, investigation and project routes enforce AIFactory project roles in grants mode (a tenant with `CFACTORY_AIFACTORY_GRANTS` and an OIDC issuer). `projects.py` `list_projects` still builds every project's name and slug before it filters by visibility:

- `derive_projects` renames an AIFactory-linked project to its full repository path when a hidden project has the same short name;
- `project_slugs` gives a visible project a `-<id>` suffix when a hidden project has the same name.

Both tell a person that a project they cannot see exists, and roughly what it is called.

Narrowed on 2026-12-12. The first draft of this task also scoped the work-item reads and the copilot. Its plan review showed that the card → work-item join is not a safe access boundary: a member can set a card's `correlation_key`. That needs an owner decision, posted on #623, so those reads stay out of this task. Live pushes and WebSockets are #636.

## Proposed outcome

- **O1.** In grants mode, the name and slug `list_projects` gives a person for each visible project are the same as they would be if the hidden projects did not exist. A visible project still resolves by its id, by the slug the person sees, by `<name>-<id8>` for the name the person sees, and by a repository path.
- **O2.** Tenant mode, org admins and service keys see exactly the names and slugs they see today.

## Affected users and systems

CFactory backend: `GET /api/projects`, project resolution (`resolve_project`, the `cfactory_list_projects` and `cfactory_resolve_project` MCP tools), and the portal views that show project names and slugs.

## Constraints

- No schema change; no change to the work-item, copilot, MCP-tool or WebSocket code paths beyond what calls `list_projects`.
- Fail closed: a project whose visibility cannot be decided stays hidden, as today.

## Open questions

None. The work-item question is on #623 for the owner.

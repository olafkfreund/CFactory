---
status: approved
issue: 623
author: olafkfreund
---

# Intent: work-item reads and project slugs respect project visibility

## Problem

Since #575, card, investigation and project routes enforce AIFactory project roles in grants mode (a tenant with `CFACTORY_AIFACTORY_GRANTS` and an OIDC issuer). The work-item reads are still tenant-wide for a signed-in person: `routes_workitems.py` (list, search, needs-you count, rollups, tokens, worker progress, cost routing, live progress snapshot, anomalies, item, timeline, process, evidence) and the copilot (`routes_copilot.py`, which answers from every work item). They expose titles, stages, costs and timelines of projects the person cannot see. Separately, `projects.py` computes project slugs over all projects before it filters by visibility, so a visible project's `-<id>` suffix reveals that a hidden project with the same name exists.

The git-config reads named in the issue already filter by `CardAccess.project_visible` on `dev`. Live pushes and WebSockets need a per-connection identity first and are split into #636.

## Proposed outcome

- **O1.** In grants mode, a person without at least viewer access to a work item's project gets no data about it from any REST work-item read: it is missing from lists, searches, counts, rollups, token totals, anomalies and the live progress snapshot, and the by-key reads answer 404 as for an unknown key.
- **O2.** A work item maps to a project only through its card (`cards.correlation_key` → `cards.project_id`); one with no card, a card with no project, or cards in different projects is visible only to an org admin.
- **O3.** The copilot answers a person only from the work items that person can see.
- **O4.** A project's slug for a person is computed from the projects that person can see, and an id-suffixed slug still resolves.
- **O5.** Tenant mode, org admins and service keys see exactly what they see today.

## Affected users and systems

CFactory backend REST API and the portal views that read it (board, search, rollups, copilot); RFactory reads through the same API.

## Constraints

- No schema change; no change to the MCP or WebSocket surfaces (#636).
- Fail closed when the mapping is missing or ambiguous.

## Open questions

None.

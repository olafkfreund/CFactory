---
status: approved
issue: 639
author: olafkfreund
---

# Intent: the investigation context route respects project visibility

## Problem

`GET /api/investigations/context` (`apps/backend/cfactory/routes_investigations.py:75`,
`investigations.py:122` `context`) takes no access dependency and makes no project check.
In grants mode, a person with a role on one project can pass any `repository_id` and read a
hidden project's repository path, default branch, head SHA and test command. The call also
makes a provider request with the tenant's credential. The repository list and investigation
card create both hide the same repository (404 `no_repository`).

The #575 spec (D4) accepted this route as tenant-level metadata. #637 (issue #623) then hid
projects a person cannot see, so the two contradict each other.

## Proposed outcome

- **O1.** In grants mode, the context route answers 404 `no_repository` for a repository whose
  project the caller cannot see, named by `repository_id` or reached through the tenant default,
  and makes no provider request for it.
- **O2.** A grants-mode caller with any role on the repository's project, and an org admin,
  get the same 200 answer as today.
- **O3.** Tenant mode (service keys, no OIDC, unbound tenant) and the MCP tool are unchanged.

## Affected users and systems

CFactory backend REST API; cockpit users in grants mode. No schema, config or deployment change.

## Constraints

- Hidden must look like unknown: the same status and reason as a missing repository.
- No provider request and no credential use before the visibility check passes.
- Reuse `CardAccess.project_visible`, the rule `create_card` already applies.

## Open questions

None. The owner decision the issue asks for (D4 of #575 against #637) is settled by the owner's
pre-approval of this wave's recommendations on 2026-12-19: the issue's recommended fix is taken,
so #637 wins and D4's exception for this route ends.

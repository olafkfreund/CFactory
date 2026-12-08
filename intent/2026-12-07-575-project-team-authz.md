---
status: approved
issue: 575
author: olafkfreund
---

# Intent — Project and team authorization inside a CFactory tenant

## Problem

Factory#3857 decided that in CFactory the tenant stays the boundary for
credentials and existing data, and that team and project authorization is
added inside it. CFactory#574 will list AIFactory registry projects in the
card picker, and the epic rule is "enforcement before wider visibility": the
picker must not let anyone see or act on more than they may today.

Today CFactory has no authorization below the tenant:

- Callers are authorized by API key and scope only
  (`apps/backend/cfactory/auth.py:120-210`, `require_scope`). Its own notes
  say every cockpit user shares one key.
- A person can be identified: `enterprise.identity_dep` verifies an OIDC ID
  token and yields `user:<email>`, but it is used only for the audit actor.
- Cards have no project. "Projects" are derived from the tenant's git
  repositories (`projects.derive_projects`, keyed by `aifactory_project_id`
  or `repo:<id>`).
- Teams, memberships and project roles exist only in AIFactory
  (`project_authz.require_project_role`, P3: scope ∩ grant, identical 404),
  which PFactory and TFactory already apply. AIFactory now offers a
  tenant-scoped registry read for services (AIFactory#2194), but it carries
  no per-user grants.

## Proposed outcome

- Every card carries the AIFactory project it belongs to, when known.
- A signed-in person sees, counts and changes only cards of projects they
  hold a role on in AIFactory, with the same role ladder (viewer, member,
  admin) and the identical 404 for a card that is unknown or invisible.
- Lists, counts, boards, search, the work-item views and every card
  mutation apply the same rule, so no route widens visibility.
- With multi-tenant off and no IdP (single-user mode), behaviour is unchanged.

## Affected users and systems

- CFactory backend (`apps/backend/cfactory/`: cards, card_ops, routes_*,
  enterprise, auth, a migration for the card project) and the cockpit UI's
  error handling for 404.
- AIFactory web-server: a service read of one user's project roles within a
  tenant (new, tenant-scoped, service-key only), if open question 1 picks it.
- Cockpit users, MCP and editor clients using API keys.

## Constraints

- Tenant remains the outer boundary; nothing here crosses tenants.
- No plaintext identity header is trusted (`enterprise.py:15-24`); a person is
  only who a verified ID token says.
- No new credential is stored in plain text; AIFactory is reached with a
  scoped service key as in AIFactory#2194.
- Must land before CFactory#574 exposes registry projects in the picker.

## Owner decisions (2026-12-07)

1. **Grants come from AIFactory.** A new tenant-scoped, service-key-only
   AIFactory read returns one user's project roles; CFactory asks per request
   with a short cache (about 60 s). Tracked as its own AIFactory issue, which
   lands first.
2. **Key-only callers keep tenant-wide access**, limited by key scopes as
   today, documented; per-project keys are a later issue.
3. **Cards with no project are visible only to tenant (org) admins** until an
   admin assigns a project.

---
status: approved
issue: 636
author: olafkfreund
---

# Intent: live pushes and WebSockets respect project visibility

## Problem

Since #575, card, investigation and project routes enforce AIFactory project
roles in grants mode. The live feed `/api/ws` (snapshot, work-item and
progress pushes), the live-agents list and the agent console socket do not: a
signed-in person still receives every project in the tenant.

What the code shows today (`main` and `dev` agree on these files):

- A work item has no project. The only link is `cards.correlation_key` →
  `cards.project_id`. A project member can set `correlation_key`, the key is
  not unique across cards, and a card key chosen by the caller becomes the
  correlation key when the card runs. So this link is not a safe access
  boundary.
- The issue says a socket carries no identity. The backend ignores it, but the
  deployed cockpit nginx already copies the ID token to
  `X-Forwarded-Id-Token` on every `/api/` request, upgrades included
  (`apps/frontend-web/nginx.conf.template`), behind an auth proxy that injects
  that token. This is read from configuration; it was not tried on the
  cluster.
- The issue says part A of #623 scoped the REST work-item reads and the
  copilot. It did not: it was narrowed to project names and slugs (#637, on
  `dev`). Those reads are still tenant-wide, so filtering pushes alone would
  hide nothing.
- Not every push is limited by tenant when multi-tenant mode is on.
- Nothing is exposed in production now: the deployed manifests set neither a
  grants binding nor multi-tenant mode (`factory-gitops` `e4de05e8`).

## Proposed outcome

- **O1.** In grants mode, `/api/ws` sends a signed-in person only the work
  items and progress of projects they can see.
- **O2.** The live-agents list and console socket show and open only agents of
  visible projects; a hidden one answers like an unknown key.
- **O3.** In grants mode, a browser-key socket without a verified identity is
  refused, and nothing is sent when grants cannot be read.
- **O4.** Tenant mode, org admins and key-only callers (editor, services)
  receive exactly what they receive today.
- **O5.** With multi-tenant mode on, no push reaches another tenant's client.
- **O6.** Removing someone's access stops their pushes within the time chosen
  in question 3.

## Affected users and systems

CFactory backend (`ws.py`, `routes_ws.py`, `routes_events.py`, `progress.py`,
`upstream_ws.py`, `routes_live_agents.py`, `live_agent_proxy.py`), the
cockpit's live views, and editor clients of the feed. No change to any factory
is intended.

## Constraints

- Same rule as REST (`access.card_access_dep`); no second authorization model.
- Fail closed: an item whose project cannot be decided, or has two answers, is
  visible to org admins only.
- The design must also check where a browser upgrade comes from.
- Before grants mode is enabled anywhere, check that the forwarded ID token is
  still unexpired at upgrade and on REST calls: the auth proxy manifest sets
  no cookie refresh. Not tested.

## Open questions

1. **How does a work item get its project?** This is the open question on
   #623 and blocks both issues.
   - A. From the repository the factory reports for the item, matched to the
     connected repository's project. No user-editable field is involved.
     Limit: only polled rows carry a repository (completion events have no
     such field), and how many work items have one was not measured.
   - B. From `correlation_key`, settable only by org admins and the system
     (the answer proposed on #623). That is not enough alone: a caller-chosen
     card key must also not be able to claim an existing work item.
   - C. Leave work items tenant-wide and close this issue.

   **Recommended: A**, with B (both rules) only if measurement shows that too
   few items carry a repository.
2. **How does a socket prove who is asking?** **Recommended:** read the ID
   token header the proxy and nginx already send on upgrade. No ticket
   endpoint.
3. **What happens to an open socket when access changes?** **Recommended:**
   check grants for each push (already cached for 60 s) and close the socket
   when its token expires; the cockpit reconnects by itself. The alternative,
   checking only at connect, keeps a removed person subscribed for as long as
   the tab stays open.
4. **Order with #623.** **Recommended:** one mapping rule for both, and ship
   the REST work-item scoping before or together with this.
5. **The multi-tenant gap (O5).** It needs none of the answers above.
   **Recommended:** split it into its own small issue so it does not wait.

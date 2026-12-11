---
status: approved
issue: 603
author: olafkfreund
---

# Intent — Work-item routes accept correlation keys that contain a slash

## Problem

Work that enters through issue intake has a correlation key of the form `owner/repo#n`. Seven CFactory backend routes take the key as one path segment, so they answer 404 for every such key:

- work-item detail, timeline, process detail and evidence media;
- worker progress and cost routing;
- the live-agent WebSocket.

Encoding the key does not help. The cockpit already sends `o%2Fr%235`, but the server decodes the path before it matches routes, so the slash splits the key. Every drill-down for an issue-keyed work item fails.

Because of this, AIFactory#2272 leaves issue keys out of `GET /api/tasks`. Issue tasks therefore still show as two rows: one keyed by bare id and one keyed by `owner/repo#n`.

Found in the AIFactory#2272 Codex review on 2026-11-28. Issue: [CFactory#603](https://github.com/olafkfreund/CFactory/issues/603).

## Proposed outcome

- All seven routes return the same result for `owner/repo#n` as they do for a plain key such as `100`.
- Routes for plain keys behave as before.
- The published API contract (`openapi.yaml`, `apps/frontend-web/src/api-contract.json`) keeps the same path names.
- Tests cover `o/r#5` on every changed route.

## Affected users and systems

- CFactory backend: `apps/backend/cfactory/routes_workitems.py` and `routes_live_agents.py`.
- Cockpit users who open an issue-keyed work item.
- AIFactory, which can carry issue keys in its task list once this is released (its own follow-up).

## Constraints

- Backend only. The cockpit client and the `ws_path` builder already encode the key and must not change.
- No change to authentication, tenant scoping or the path-traversal check on evidence names.
- No change to path names in the API contract.
- Smallest change: other teams edit nearby code in the same wave.
- No cluster, gitops or deployment change.

## Open questions

None.

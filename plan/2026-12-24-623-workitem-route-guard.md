---
status: approved
issue: 623
tiers:
  1: "light - one new test file, no code change"
reviewers:
  - agy (diff) # a provider other than the implementer
files:
  - plan/2026-12-24-623-workitem-route-guard.md
  - tests/test_workitem_route_table.py
dependencies: []
---

# Plan: a new work-item route cannot skip the visibility rule

## Why

#623 reported that `/api/workitems` answered with items of every project. That is fixed on dev:
#637 (names and slugs), #636 and #664 (work items by project), #661 (cards). The behaviour tests
cover the routes that exist. Nothing fails when a new route reads the whole store without the rule.

## Proposed outcome

- **O1.** A test fails when a route is added that takes the unfiltered work-item store and is not
  listed with a reason, or when a new module builds the store itself.

## Design

One test file walks the routes of the real app and their dependencies, and the source of the
package. The routes and modules that may use the whole store are listed with the reason. Not seen,
and named in the file: a new read inside a listed module, and dependencies given to
`include_router()`.

Rejected: a lint rule (it cannot follow FastAPI dependencies); more behaviour tests (they cannot
cover a route that does not exist yet).

Risk: none at run time. A person who adds a route with a good reason has to list it.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a new unfiltered route or store fails a test | `pytest tests/test_workitem_route_table.py`, and the same with such a route added | pre-merge |

## Steps

1. Add `tests/test_workitem_route_table.py` → verify by
   `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_workitem_route_table.py`
   Deps: none
   Traps: no code change belongs here
   Skills: none

## Tests

The command of step 1 passes. With `visible_store_dep` replaced by `store_dep` in a route, it fails.

## Rollback

Delete the test file.

## Deviations

None yet.

## Evidence

- 1 red: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_workitem_route_table.py` with the unfiltered store in routes_live_agents.py → 1 failed
- 1 red: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_workitem_route_table.py` with a new module that queries WorkItemRow → 1 failed
- 1: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_workitem_route_table.py` → 2 passed
- O1: tests/test_workitem_route_table.py

## Review triage

- agy-diff r1: 4 findings
- agy-diff r1 F1 [blocker] high `tests/test_workitem_route_table.py:72`: `create_app()` is called with default settings, where `Settings.investigations` is `"off"` (`apps/backend/cfactory/config.py => fixed (7a007ffa5f)
- agy-diff r1 F2 medium `tests/test_workitem_route_table.py:59-68`: `_builds_store()` only checks AST `id`/`attr` names for `"get_store"` and `ast.Call.func` for `"WorkItemStore"`. A new  => fixed (7a007ffa5f)
- agy-diff r1 F3 low `tests/test_workitem_route_table.py:59-68,90`: `_builds_store()` misses import aliases (`from cfactory.store import get_store as gs` or `WorkItemStore as Store`, sinc => fixed (7a007ffa5f)
- agy-diff r1 F4 low `tests/test_workitem_route_table.py:51-56`: `_routes()` checks `getattr(route, "original_router", None)`, whereas a Starlette `Mount` (from `app.mount(...)`) exposes  => fixed (7a007ffa5f)

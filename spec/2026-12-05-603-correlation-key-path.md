---
status: approved
issue: 603
intent: intent/2026-12-05-603-correlation-key-path.md
---

# Spec — Work-item routes accept correlation keys that contain a slash

## Design

Use Starlette's `path` converter for the key on the seven affected routes: `{correlation_key}` becomes `{correlation_key:path}`. The converter matches across `/`, so `owner/repo#n` reaches the handler as one string. Handlers, stores and adapters do not change.

Routes (line numbers at `origin/dev` d510f1d):

| File | Line | Route |
| ---- | ---- | ----- |
| `apps/backend/cfactory/routes_workitems.py` | 100 | `GET /api/tasks/{correlation_key}/worker-progress` |
| same | 116 | `GET /api/tasks/{correlation_key}/cost-routing` |
| same | 149 | `GET /api/workitems/{correlation_key}` |
| same | 160 | `GET /api/workitems/{correlation_key}/timeline` |
| same | 171 | `GET /api/workitems/{correlation_key}/process` |
| same | 189 | `GET /api/workitems/{correlation_key}/evidence/{kind}/{name}` |
| `apps/backend/cfactory/routes_live_agents.py` | 58 | `WS /api/live-agents/{correlation_key}/ws` |

Decisions:

1. **Route order.** Starlette takes the first route that matches, in declaration order. With the converter, the bare detail route `/api/workitems/{correlation_key:path}` also matches `/api/workitems/100/timeline`. So the `get_workitem` function moves below `get_evidence_media`, to the end of `routes_workitems.py`. A one-line comment above it says why it must stay last. The function body does not change.
2. **No client change.** `apps/frontend-web/src/api.ts` encodes the key with `encodeURIComponent`, and `apps/backend/cfactory/live_agents.py:76` builds `ws_path` with `quote(key, safe='')`. The server decodes `%2F` and `%23` before matching, so both the encoded and the decoded slash form reach the same handler.
3. **No contract change.** FastAPI drops the converter from OpenAPI path names. `openapi.yaml` and `apps/frontend-web/src/api-contract.json` stay as they are.
4. **`{kind}` and `{name}` stay single segments**, so the traversal check on `name` in `get_evidence_media` keeps its meaning.

Checked in a scratch copy of the backend at d510f1d (not committed):

- With the converter and no reorder, `/api/workitems/100/timeline` returns 404 `no work item for '100/timeline'`. This confirms the order trap.
- With the reorder, detail, timeline, process, worker-progress and cost-routing return 200 for `/…/o%2Fr%235…`; evidence reaches its handler with key `o/r#5`; the WebSocket at `/api/live-agents/o%2Fr%235/ws` streams; `/api/workitems/100/timeline` returns the timeline.
- `app.openapi()` lists the same seven path names as before, and `scripts/dump_api_contract.py --check` reports the committed contract up to date.
- The 131 existing tests in the seven test files named under Verification pass.

## Alternatives rejected

- **Key as a query parameter** (`/api/workitems?key=…`): changes path names, the API contract, the cockpit client and the MCP tools. Much larger than the bug.
- **Double-encode the key in the client** (`%252F`) and decode in each handler: needs client and backend changes, and breaks any caller that encodes once.
- **A second set of routes `/{owner}/{repo}/…`**: duplicates seven routes and ties the route shape to one key format.
- **Keep the order and add a regex that excludes suffixes from the bare route**: more code than moving one function, and easy to get wrong when a suffix is added.

## Risks

- **A later `GET /api/workitems/<anything>` route is hidden by the bare route** if it is declared after it, in this file or in a router included after `routes_workitems` in `app.py`. No such route exists today (only `/api/workitems` itself, which has no trailing segment). The comment on the bare route and the order test guard this.
- **A key that ends in `/timeline`, `/process`, `/evidence/<a>/<b>`** cannot be fetched through the bare route. Keys are `owner/repo#n` or plain ids, so this is accepted.
- **An unencoded `#` in a URL** is a fragment and never reaches the server. Callers must send `%23`; the cockpit and `ws_path` already do. No change.
- **Proxies.** Not checked: whether the production ingress or the frontend proxy passes `%2F` through, decodes it or rejects it. The backend is correct for both the encoded and the decoded form. A proxy that rejects encoded slashes would need its own issue.
- **Unknown multi-segment paths under `/api/workitems/`** now return the handler's 404 (`no work item for …`) instead of the router's 404. Same status code.

## Verification

- New tests in `tests/test_workitems_api.py`: `o/r#5`, requested as `o%2Fr%235`, on detail, timeline, process, worker-progress, cost-routing and evidence; one test that `/api/workitems/100/timeline` still returns the timeline; one test of the decoded-slash form.
- New test in `tests/test_live_agent_proxy.py`: the WebSocket at `/api/live-agents/o%2Fr%235/ws`.
- The new slash tests fail on `origin/dev` and pass with the change. The order test fails if the bare route is moved back above the suffixed routes.
- Existing tests pass: `tests/test_workitems_api.py`, `test_live_agent_proxy.py`, `test_task_process.py`, `test_tenant_scoping.py`, `test_token_gated_api.py`, `test_cost_routing.py`, `test_workers.py`.
- `PYTHONPATH=apps/backend python scripts/dump_api_contract.py --check` passes with no regenerated file.
- CI: `Backend pytest`, `Frontend typecheck + build`, and the ruff and mypy ratchets on the two changed backend files.

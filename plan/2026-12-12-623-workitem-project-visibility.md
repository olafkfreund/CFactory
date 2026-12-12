---
status: draft
issue: 623
spec: spec/2026-12-12-623-workitem-project-visibility.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages
tiers:
  1: "heavy — authorization on every work-item read"
reviewers:
  - codex (plan) # agent-team: default plan reviewer; the step is heavy
  - codex (diff) # a provider other than the implementer (agy)
files:
  - apps/backend/cfactory/access.py
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/routes_workitems.py
  - apps/backend/cfactory/routes_copilot.py
  - apps/backend/cfactory/copilot/service.py
  - apps/backend/cfactory/copilot/tools.py
  - apps/backend/cfactory/copilot/anomalies.py
  - apps/backend/cfactory/task_process.py
  - apps/backend/cfactory/projects.py
  - tests/test_workitem_visibility.py
  - tests/test_projects.py
  - tests/test_copilot.py
  - plan/2026-12-12-623-workitem-project-visibility.md
dependencies: []
---

# Plan: work-item reads and project slugs respect project visibility

CFactory, branch `fix/623-workitem-project-visibility` off `dev`. The PR says `Refs #623` (part A; part B is #636) and closes nothing until the owner closes #623.

## Decisions carried from the spec

- `access.py`: `visible_correlation_keys(cards: CardStore, access: CardAccess) -> frozenset[str] | None`. It returns `None` when `access.mode == "tenant"` or `access.org_admin`. Otherwise it groups `cards.list()` by `card.correlation_key` (skip falsy) into sets of `card.project_id`. A key is in the result only if its set has exactly one element, that element is not `None`, and `access.project_visible(it)` holds.
- `store.py`:
  - `class WorkItemReader(Protocol)` with `list(self) -> list[WorkItem]` and `get(self, correlation_key: str) -> WorkItem | None`.
  - `class VisibleWorkItems` taking `(store: WorkItemReader, keys: frozenset[str])`: `list()` returns `[wi for wi in store.list() if wi.correlation_key in keys]`; `get(k)` returns `store.get(k) if k in keys else None`.
- Re-annotate only the `store` parameter from `WorkItemStore` to `WorkItemReader` in these read helpers (they call only `list()`/`get()`; keep everything else):
  - `copilot/tools.py`: `summarize_timeline`, `rollups`, `token_totals`, `token_by_worker`, `worker_progress`, `cost_routing`, `rollups_summary_line`;
  - `copilot/anomalies.py`: `detect_anomalies`, `anomalies_summary_line`;
  - `copilot/service.py`: `build_board_snapshot`;
  - `task_process.py`: `build_process_detail`.
  If one of them calls another store method, stop and report it; do not widen the Protocol.
- `access.py`:
  - `visible_workitems_dep(store: Annotated[WorkItemStore, Depends(store_dep)], cards: Annotated[CardStore, Depends(cards_store_dep)], access: Annotated[CardAccess, Depends(card_access_dep)]) -> WorkItemReader`: the raw store when the keys are `None`, else `VisibleWorkItems(store, keys)`.
  - `visible_keys_dep(cards, access) -> frozenset[str] | None`, the same two dependencies, returning the keys.
  - Import `store_dep` from `.api_deps` as the file already does for `cards_store_dep`.
- `routes_workitems.py`: every handler that takes `store: Annotated[WorkItemStore, Depends(store_dep)]` takes `store: Annotated[WorkItemReader, Depends(visible_workitems_dep)]` instead. By-key handlers keep their 404 on a `None` item. `GET /api/progress` adds `keys: Annotated[frozenset[str] | None, Depends(visible_keys_dep)]` and keeps only snapshot items whose `correlation_key` is in `keys` (all when `None`).
- `copilot/service.py`: `Copilot.ask(self, question, store: WorkItemReader | None = None)` uses `reader = store or self._store` for the items, the two summary lines and the board snapshot. `routes_copilot.py` `copilot_ask` adds `store: Annotated[WorkItemReader, Depends(visible_workitems_dep)]` and calls `copilot.ask(question, store=store)`. Keep the existing threadpool/async handling.
- `projects.py` `list_projects` (about lines 185-216): build the visible list first with the existing predicate (`access.project_visible(project["id"] if project["id"] in project_ids else None)`), then `slugs = project_slugs(visible)`, then return `[{**p, "slug": slugs[p["id"]]} for p in visible]`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Hidden work items are absent from every REST work-item read; by-key reads 404 | test_workitem_routes_hide_invisible_items (route sweep) | pre-merge |
| O2 Mapping only through the card; missing, unassigned or ambiguous mappings are admin-only | test_visible_keys_mapping_rules | pre-merge |
| O3 The copilot sees only visible items | test_copilot_ask_uses_visible_items | pre-merge |
| O4 Slugs computed over visible projects; the suffixed form resolves | test_slug_ignores_hidden_collision | pre-merge |
| O5 Tenant mode, org admins and service keys unchanged | existing tests plus test_visible_keys_mapping_rules (tenant and admin give None) | pre-merge |

## Steps

1. Apply the decisions. Tests:
   - New `tests/test_workitem_visibility.py`:
     - `test_visible_keys_mapping_rules`: build a `CardStore` on a tmp sqlite file, create cards with `store.create(CardCreate(...), project_id=...)` and set `correlation_key` the way `tests/test_card_access.py` or `tests/test_cards_api.py` already does. Cases:
       - `k-vis` on project `p` gives visible for `CardAccess(mode="grants", roles={"p": "viewer"})`;
       - `k-other` on project `q` is hidden;
       - `k-none` on a card without a project is hidden;
       - `k-amb` on cards in `p` and `q` is hidden;
       - a work-item key with no card is hidden;
       - tenant access and `org_admin=True` give `None`.
     - `test_workitem_routes_hide_invisible_items`: reuse the `board` fixture and `_person(...)` helper from `tests/test_card_access.py` (import them, or move them into `tests/conftest.py` only if importing them is not possible; say which in the report). Seed the board's work-item store with one item whose card is in a project the person cannot see and one in a project they can (override `store_dep` in the board app the way that file overrides other dependencies if needed). Then:
       - `GET` `/api/workitems`, `/api/search?q=<title word>`, `/api/needs-you/count`, `/api/rollups`, `/api/tokens`, `/api/tokens/by_worker`, `/api/anomalies` and `/api/progress` never mention the hidden key or title;
       - `GET` `/api/workitems/{hidden}`, `/timeline`, `/process`, `/api/tasks/{hidden}/worker-progress` and `/cost-routing` answer exactly as for a key that does not exist;
       - the visible item is returned.
       Add an assertion that every `GET` route path starting with `/api/workitems`, `/api/tasks/` or `/api/search` mounted on the app is in the sweep list, so a new route cannot skip the filter.
   - `tests/test_copilot.py`: `test_copilot_ask_uses_visible_items`. A recording runner; call `Copilot(store, runner=...).ask("q", store=VisibleWorkItems(store, frozenset({"k-vis"})))`. Assert the hidden title is absent from the recorded context and `work_items_considered == 1`.
   - `tests/test_projects.py`: `test_slug_ignores_hidden_collision`. Two projects with the same name, one visible and one hidden (use the helpers that file already has for registry or manual projects and an access object with a role on one). For the viewer, `list_projects` gives the visible one the bare slug, and `resolve_project(store, "<name>-<id8>", access)` still finds it.
   → verify by (from the worktree root):
   ```bash
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest tests/test_workitem_visibility.py tests/test_card_access.py tests/test_workitems_api.py tests/test_copilot.py tests/test_copilot_tools.py tests/test_anomalies.py tests/test_progress.py tests/test_projects.py tests/test_search_api.py -q
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest -q -x
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/python scripts/ratchet_lint.py --tool mypy --base origin/dev --package apps/backend --package scripts
   ```
   (The ratchet reads committed files only; the manager runs the two ratchet lines after committing if they show nothing for uncommitted work.)
   Red run: `test_workitem_routes_hide_invisible_items` fails before the change (the hidden item is listed).
   Deps: none
   Traps:
   - CF tests need `PYTHONPATH=apps/backend` and the main checkout's venv; the worktree has none.
   - `apps/backend/runners/github/` is vendored and drift-checked: do not touch it.
   - Do not change the MCP tools or the WebSocket code (#636).
   - Never stage, commit or push; the manager does.

## Post-merge

None.

## Tests

The commands under step 1, all green.

## Rollback

Revert the merge commit.

## Deviations

None yet.

## Evidence

## Review triage

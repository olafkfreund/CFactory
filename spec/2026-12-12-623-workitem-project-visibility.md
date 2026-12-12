---
status: approved
issue: 623
intent: intent/2026-12-12-623-workitem-project-visibility.md
---

# Spec: work-item reads and project slugs respect project visibility

## Design

1. **Which work items a person may see** (`apps/backend/cfactory/access.py`). New `visible_correlation_keys(cards: CardStore, access: CardAccess) -> frozenset[str] | None`. It returns `None` (no filter) when `access.mode == "tenant"` or `access.org_admin`. Otherwise it groups `cards.list()` by `correlation_key` (skipping cards without one) into sets of `project_id`. A key is visible only when its set holds exactly one project id, that id is not `None`, and `access.project_visible(id)` is true. Work items with no card are therefore hidden (O2). Ambiguous keys (a bare issue number on cards in two projects) are hidden too.
2. **A filtered read view** (`apps/backend/cfactory/store.py`). New `typing.Protocol` `WorkItemReader` with `list() -> list[WorkItem]` and `get(correlation_key) -> WorkItem | None`, and a class `VisibleWorkItems(store, keys)` implementing it: `list()` keeps items whose `correlation_key` is in `keys`, and `get()` returns `None` for any other key. The read helpers that take a store, and only read it, are re-annotated from `WorkItemStore` to `WorkItemReader`:
   - in `copilot/tools.py`: `summarize_timeline`, `rollups`, `token_totals`, `token_by_worker`, `worker_progress`, `cost_routing`, `rollups_summary_line`;
   - in `copilot/anomalies.py`: `detect_anomalies`, `anomalies_summary_line`;
   - in `copilot/service.py`: `build_board_snapshot`;
   - in `task_process.py`: `build_process_detail`.
   They already call only `list()` and `get()`.
3. **Dependency** (`apps/backend/cfactory/access.py`). `visible_workitems_dep(store=Depends(store_dep), cards=Depends(cards_store_dep), access=Depends(card_access_dep)) -> WorkItemReader` returns the raw store when the keys are `None`, else `VisibleWorkItems(store, keys)`. Every handler in `routes_workitems.py` that takes `store_dep` takes this instead. By-key handlers keep their existing 404 for a `None` item, so a hidden key looks unknown. `GET /api/progress` takes the keys too (a small `visible_keys_dep`) and drops snapshot items whose `correlation_key` is not visible.
4. **Copilot.** `Copilot.ask(question, store: WorkItemReader | None = None)` reads from `store or self._store`. `POST /api/copilot/ask` passes the visible reader, so `work_items_considered` counts only visible items (O3).
5. **Slugs** (`apps/backend/cfactory/projects.py` `list_projects`). Filter by `access.project_visible(...)` first (the existing predicate), then run `project_slugs` over the visible list only. `matching_projects` already accepts the `<name>-<id8>` form for any listed project, so links made by an admin still resolve for a viewer (O4).

## Alternatives rejected

- Adding `project_id` to `WorkItemRow`: a schema change plus a backfill; the card already carries the project.
- 403 on hidden by-key reads: it reveals that the key exists; 404 matches the card routes (#575).
- Picking the oldest card for an ambiguous key (`get_by_correlation_key`): that is right for write-back, but wrong for an access decision.

## Risks

- `cards.list()` runs once per request in grants mode. Card counts per tenant are small (hundreds). Tenant mode skips it.
- Work items that never got a card are hidden from non-admins in grants mode. That is the fail-closed choice.
- A slug can change for a viewer when a hidden colliding project appears or goes. The `-<id8>` form stays stable.

## Verification

- O1: for each work-item route, a grants-mode person with no role on the item's project sees the same response as for a missing key; with viewer access they see the item.
- O2: unit tests of `visible_correlation_keys`: no card, a card without a project, and two cards in two projects are hidden; org admin and tenant mode get `None`.
- O3: the copilot test's runner records its context; a hidden item's title is absent and `work_items_considered` counts only visible items.
- O4: a test with a visible and a hidden project of the same name: the visible one's slug has no suffix for the viewer, and its suffixed form still resolves.
- O5: the existing work-item, copilot, projects and card-access tests pass unchanged.

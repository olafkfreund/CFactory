---
status: approved
issue: 623
spec: spec/2026-12-12-623-workitem-project-visibility.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages
tiers:
  1: "heavy — authorization: what a grants-mode person learns about hidden projects"
reviewers:
  - codex (plan) # agent-team: default plan reviewer; the step is heavy
  - codex (diff) # a provider other than the implementer (agy)
files:
  - apps/backend/cfactory/projects.py
  - tests/test_projects.py
  - plan/2026-12-12-623-workitem-project-visibility.md
dependencies: []
---

# Plan: project names and slugs respect project visibility

In grants mode, `list_projects` must name and slug the projects a person can see as if hidden projects did not exist. The visibility rule is unchanged: `access.project_visible(pid)`, where `pid` is the AIFactory project id, or `None` for a manual repository without one. Apply it before `derive_projects` and `project_slugs`, not after. Tenant mode and org admins see the same list as today. The work-item reads are out of scope (owner decision on #623), and so are WebSockets (#636).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Visible names and slugs ignore hidden projects; id, own slug, own name-id8 and paths resolve | test_hidden_projects_do_not_shape_visible_names, test_hidden_registry_slug_is_not_reserved, test_synthetic_repo_id_link_shows_only_linked_row | pre-merge |
| O2 Tenant mode, org admins and service keys unchanged | existing tests/test_projects.py plus the org-admin assertion | pre-merge |

## Steps

1. `apps/backend/cfactory/projects.py` `list_projects` (about lines 185-216):
   - Build `manual` only from rows where `row.aifactory_project_id not in registry_ids and access.project_visible(row.aifactory_project_id)`.
   - When `bound`, extend with `_registry_project_view(project, hosts, rows)` only for `project in snapshot if access.project_visible(project.id)`. Keep `rows = repository_index(repositories)` over all repositories: a registry project's view reads its own rows.
   - Then `slugs = project_slugs(projects)` and `return [{**project, "slug": slugs[project["id"]]} for project in projects]`.
   - Delete the now-unused `project_ids` set and the trailing filter.
   - Leave `derive_projects`, `project_slugs` and `matching_projects` unchanged.

   Tests, in `tests/test_projects.py`: add `test_hidden_projects_do_not_shape_visible_names`. Build a `CardStore` with a git connection and repositories the way `test_rest_and_mcp_are_read_scoped_and_tenant_bound` (about line 63) does.
   - Manual case: two repositories linked to AIFactory projects `p-vis` and `p-hid`, with paths `acme/widgets` and `other/widgets` (same short name, different paths). With `CardAccess(mode="grants", roles={"p-vis": "viewer"})`:
     - `list_projects(store, access)` has exactly one project, named `widgets` with slug `widgets`;
     - `resolve_project(store, f"widgets-{slugify('p-vis','project')[:8]}", access)` returns it.
   - Same case with `CardAccess(mode="grants", org_admin=True)`: the list equals `list_projects(store)`, which is tenant mode (O2).
   - In the same test, the narrowed promise: take a counter-form slug (`…-2`) from the admin listing, if the fixture produces one, and assert `resolve_project` returns `{"error": "unknown"}` for the viewer. If the fixture cannot produce a counter form, assert instead that the viewer's own `<name>-<id8>` resolves.
   - `test_hidden_registry_slug_is_not_reserved` (required). Use the bound-settings and registry snapshot setup from `tests/test_card_access.py:825-843`: `_settings(aifactory_registry=...)`, monkeypatch `registry._snapshots` to `{}`, and `registry.fetch_registry` to return a snapshot. The snapshot holds a hidden `RegistryProject(id="p-hid", slug="widgets", name="widgets", ...)` plus one visible manual repository whose project short name is `widgets`.
     - For `CardAccess(mode="grants", roles={"p-vis": "viewer"})`, `list_projects(store, access, settings=settings)` holds only the manual project, with slug `widgets`.
     - For an org admin, the manual project's slug is suffixed (the collision is still visible to admins).
     - Copy the helpers you need (`_settings`, the `board` fixture pieces) or import them; do not change test_card_access.py.
   - `test_synthetic_repo_id_link_shows_only_linked_row`: row A has no AIFactory id (synthetic id `repo:<A.id>`); row B is linked to `aifactory_project_id=f"repo:{A.id}"`. For `CardAccess(mode="grants", roles={f"repo:{A.id}": "viewer"})`, the listed project's `repository_ids` are `[B.id]` only. If `GitRepositoryCreate` refuses that id, say so and drop this test.

   Verify, from the worktree root:
   ```
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest tests/test_projects.py tests/test_card_access.py -q
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest -q -x
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff check apps/backend/cfactory/projects.py tests/test_projects.py && /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff format --check apps/backend/cfactory/projects.py tests/test_projects.py
   ```
   Red run: the new test fails before the change; the visible project is named `acme/widgets` or slugged `widgets-…`.
   Deps: none
   Traps:
   - CF tests need `PYTHONPATH=apps/backend` and the main checkout's venv; the worktree has none.
   - `apps/backend/runners/github/` is vendored and drift-checked: do not touch it.
   - Never stage, commit or push; the manager does.

## Post-merge

None.

## Tests

The commands under step 1, all green. The manager runs `scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts`, with and without `--tool mypy`, after committing.

## Rollback

Revert the merge commit.

## Deviations

None yet.

## Evidence

- 1: `PYTHONPATH=apps/backend pytest tests/test_projects.py tests/test_card_access.py -q` → 67 passed; `PYTHONPATH=apps/backend pytest -q --ignore=tests/test_card_lifecycle_model.py` → 1781 passed, 1 skipped (that file needs factory_cli, absent from the local venv); `ruff check` and `ruff format --check` → clean
- 1 red: `PYTHONPATH=apps/backend pytest tests/test_projects.py -q` (before the change) → 3 failed: assert 'acme/widgets' == 'widgets'; assert 'widgets-p-vis' == 'widgets'; assert [1, 2] == [2]
- O1: `PYTHONPATH=apps/backend pytest tests/test_projects.py -q` → 6 passed (hidden-name, hidden-registry with the forced counter slug, synthetic repo id)
- O2: `PYTHONPATH=apps/backend pytest tests/test_projects.py tests/test_card_access.py -q` → 67 passed (existing tests unchanged; org-admin assertion in test_hidden_projects_do_not_shape_visible_names)

## Review triage

- codex-plan r1: 11 findings (on the first, wider draft)
- codex-plan r1 F1 [blocker] cards.correlation_key is member-writable, so the card → work-item join lets a member grant themselves access => rejected: work-item scope removed; owner question posted on #623
- codex-plan r1 F2 [blocker] tenant scoping when grants mode runs without multi_tenant => rejected: work-item scope removed; listed on #623
- codex-plan r1 F3 [blocker] /api/activity and /api/actions/propose not covered => rejected: work-item scope removed; listed on #623
- codex-plan r1 F4 [blocker] REST /api/live-agents list not covered => rejected: work-item scope removed; listed on #623
- codex-plan r1 F5 [blocker] progress hub records carry no tenant => rejected: work-item scope removed; listed on #623 and #636
- codex-plan r1 F6 [blocker] derive_projects renames on collision before the slug filter => fixed (spec design 1: filter repositories before derive_projects)
- codex-plan r1 F7 evidence sweep over every work-item route => rejected: work-item scope removed
- codex-plan r1 F8 aggregate-route tests => rejected: work-item scope removed
- codex-plan r1 F9 task_process helper annotations => rejected: work-item scope removed
- codex-plan r1 F10 200-vs-404 contracts for /process and /worker-progress => rejected: work-item scope removed
- codex-plan r1 F11 copilot HTTP test => rejected: work-item scope removed
- codex-plan r2: 3 findings
- codex-plan r2 F1 [blocker] the test builds the suffixed slug from the viewer's name, so it never proves an admin-issued link still resolves, and some admin forms do not => fixed (intent O1 and spec narrowed: id, own slug, own name-id8 and paths resolve; collision-only forms intentionally do not, since resolving them would reveal the hidden collision; test asserts both)
- codex-plan r2 F2 the registry case could be skipped; no helper in test_projects.py => fixed (required test_hidden_registry_slug_is_not_reserved using the test_card_access.py setup)
- codex-plan r2 F3 a linked id can equal a synthetic repo:<id>, so the per-row filter is not exactly equivalent => fixed (spec records the safer exception; test_synthetic_repo_id_link_shows_only_linked_row)

- codex-diff r1: 1 finding
- codex-diff r1 F1 the counter-slug assertion was conditional and never ran (the fixture gave no -2 slug) => fixed (test_hidden_registry_slug_is_not_reserved: two hidden registry slugs force widgets-p-vis-2 for the admin; the viewer resolves widgets, widgets-p-vis and p-vis, and gets unknown for the -2 form, unconditionally)
- codex-diff r2: 0 findings (READY; it confirmed that accepting admin-only forms makes the test fail)

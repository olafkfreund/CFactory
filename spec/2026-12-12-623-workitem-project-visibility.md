---
status: approved
issue: 623
intent: intent/2026-12-12-623-workitem-project-visibility.md
---

# Spec: project names and slugs respect project visibility

## Design

In `apps/backend/cfactory/projects.py` `list_projects`, filter by visibility first, then compute names and slugs over what is left. The visibility rule does not change: a project is visible when `access.project_visible(pid)` is true, where `pid` is its AIFactory project id, or `None` for a manual repository with no AIFactory id.

1. **Manual repositories:** keep a row only when `access.project_visible(row.aifactory_project_id)`, before `derive_projects`. This is the same rule as today, applied per repository instead of per derived project, because a derived project's id is its `aifactory_project_id` or `repo:<id>` (which maps to `None`). `derive_projects` then sees only visible repositories, so its collision rename cannot point at a hidden project.
2. **Registry projects:** extend with `_registry_project_view(...)` only for snapshot projects where `access.project_visible(project.id)`.
3. Run `project_slugs` over that list and return it with the slugs; the separate filter at the end goes away.

`matching_projects` already accepts the `<name>-<id8>` form for any listed project, so a suffixed link made by an admin still resolves for a viewer. In tenant mode and for org admins `project_visible` is always true, so the result is the same list in the same order as today (O2).

## Alternatives rejected

- **Keep computing over all projects and strip the suffix afterwards.** It needs a second collision pass, and that pass would still be ordered by hidden projects.
- **Scope the work-item reads in the same PR.** The plan review found a trust problem in the card → work-item join (a member can write `correlation_key`), plus uncovered routes. That is an owner decision on #623.

## Risks

- A viewer's slug can change when a hidden colliding project appears or goes away. The `-<id8>` form stays stable.
- A repository whose project is hidden no longer adds itself to a visible project. This cannot happen today: repositories of one derived project share one `aifactory_project_id`, so they are either all visible or all hidden.

## Verification

- O1: a grants-mode test with two manual repositories whose projects share a short name and different paths, one project visible:
  - the visible project gets its bare short name and a bare slug;
  - its `<name>-<id8>` form still resolves through `resolve_project`;
  - the hidden project is absent.
  The same check with a registry project as the hidden one.
- O2: the existing `tests/test_projects.py` tests pass unchanged; an org-admin access object gives the same list as tenant mode.

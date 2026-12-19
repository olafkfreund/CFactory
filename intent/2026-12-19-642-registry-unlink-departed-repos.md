---
status: approved
issue: 642
author: olafkfreund
---

# Intent: a registry repository that leaves an active project stops being visible to that project's members

## Problem

`reconcile_registry` (`apps/backend/cfactory/reconcile.py`) never changes an existing
`aifactory_project_id` on a `git_repository` row. When the AIFactory registry removes a
repository from a project that stays active, or moves it to another project, the row keeps
its old link. Under project grants (`CardAccess(mode="grants")`), members of the old project
keep seeing the repository, and after a move members of the new project cannot see it.

Spec `2026-11-23-574-cards-target-projects.md` D2 says a link is never edited, but it only
considered projects that are archived, renamed or gone, not a repository leaving a project
that stays active.

## Proposed outcome

- **O1.** After a registry refresh, a `source == "registry"` repository that an active project in the snapshot no longer lists is not visible to that project's members.
- **O2.** After a registry refresh, a registry repository moved from project p to project q is visible to q's members and not to p's, on the same row.
- **O3.** Hand-made rows, and rows of archived projects or projects absent from the snapshot, keep their link as today.

## Affected users and systems

CFactory backend (`reconcile.py`), tenants using project grants. No schema change.

## Constraints

- Must fail closed: an unlinked row has `aifactory_project_id = NULL`, which grants-mode users cannot see.
- Must not touch `source == "manual"` rows, nor rows of archived or absent projects (#574 D2, `tests/test_reconcile.py::test_registry_repository_stays_listed_when_its_project_leaves_the_snapshot`).
- No deploy, no migration.

## Open questions

None. Settled by the owner's instruction of 2026-12-19 to use the recommendation: the issue's
proposed fix is taken, and cards already created on such a repository keep their own
`project_id` (out of scope here).

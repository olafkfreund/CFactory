---
status: approved
issue: 642
intent: intent/2026-12-19-642-registry-unlink-departed-repos.md
---

# Spec: unlink registry repositories that left an active project

## Design

In `reconcile_registry` (`apps/backend/cfactory/reconcile.py`), before the linking loop:

1. Build `listed: dict[str, set[tuple[int, str]]]`: for each snapshot project that the loop
   would link (`not project.archived and 0 < len(project.id) <= _PROJECT_ID_MAX`), the set of
   `match_repository(repo, hosts)` results that are tuples (`(connection_id, path.casefold())`).
2. For each row in the `repositories` index (skip `None` entries, the case-only duplicates):
   if `row.source == "registry"`, `row.aifactory_project_id in listed`, and the row's key
   `(row.connection_id, row.project.casefold())` is not in `listed[row.aifactory_project_id]`,
   set `row.aifactory_project_id = None`.

The existing loop then relinks a moved repository in the same pass, because `_link_project`
already links a row whose `aifactory_project_id is None`. No new row, no delete, no schema change.

This amends #574 spec D2 ("never edit or overwrite a link"): the rule still holds for
hand-made rows and for archived, renamed or absent projects; it no longer holds for a
registry-made row whose still-active project stopped listing it.

Fail closed: a repository the project lists but that does not match now (registry status
not `ok`, connection missing or ambiguous) is unlinked too. `CardAccess._allows` returns
False for a `None` project in grants mode, and the row is relinked on the first refresh in
which it matches again.

Cards already created on such a repository keep their own `project_id` (owner instruction
2026-12-19: use the recommendation; out of scope).

## Alternatives rejected

- Delete the row: loses `import_enabled` and other settings, and breaks cards that point at it.
- Overwrite the link only on a move: leaves the plain removal leak open.
- Keep the link while any repository of the project fails to match: one permanently
  unmatchable repository would disable the fix for the whole project; fails open.
- Also re-home existing cards: a separate decision with its own data change.

## Risks

- A transient registry `conflict`/`unresolved` status hides the repository from project
  members until the next good refresh. Org admins and tenant mode still see it.
- In tenant mode an unlinked registry row lists as its own `repo:<id>` project
  (`projects.py`), as any unbound row does.
- If two active projects list the same repository, the first in snapshot order gets the
  link, as today.

## Verification

- O1: new test in `tests/test_reconcile.py`: apply `[p(a, b)]`, then `[p(a)]`; row b has `aifactory_project_id is None` and `CardAccess(mode="grants", roles={"p": "viewer"}).project_visible(...)` is False. Red before the change.
- O2: new test: apply `[p(a)]`, then `[p(), q(a)]`; the same row id is linked to `q`; a q viewer sees it, a p viewer does not. Red before the change.
- O3: new test: a `manual` row linked to `p` and not listed, and a registry row of an archived `p`, keep their link; the existing `test_registry_repository_stays_listed_when_its_project_leaves_the_snapshot` still passes.

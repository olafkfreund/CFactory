---
status: approved
issue: 642
spec: spec/2026-12-19-642-registry-unlink-departed-repos.md
tiers:
  1: "heavy — changes which project members can see a repository (access control), though small"
  2: "light — one-line pointer in an existing spec, no code"
reviewers:
  - "claude (plan): one fresh Claude plan review; step 1 is heavy"
  - "claude (diff): one fresh Claude diff review, given only this plan, git diff and the reviewer contract"
files:
  - apps/backend/cfactory/reconcile.py
  - tests/test_reconcile.py
  - spec/2026-11-23-574-cards-target-projects.md  # D2 pointer to this amendment
  - intent/2026-12-19-642-registry-unlink-departed-repos.md
  - spec/2026-12-19-642-registry-unlink-departed-repos.md
  - plan/2026-12-19-642-registry-unlink-departed-repos.md
dependencies: []
---

# Plan: unlink registry repositories that left an active project

CFactory, branch `fix/642-registry-unlink-departed-repos` off `dev`. The PR says `Closes #642`.
Claude implements every step (no `coders:`).

## Decisions carried from the spec

- In `reconcile_registry` (`apps/backend/cfactory/reconcile.py`, about line 107), after
  `repositories` is built and before the `for project in projects` loop:
  - `listed: dict[str, set[tuple[int, str]]]`: for each project with
    `not project.archived and 0 < len(project.id) <= _PROJECT_ID_MAX` (the loop's own
    condition; share it, do not write it twice), the tuple results of
    `match_repository(repo, hosts)` over `project.repositories` (string results are skipped).
  - for each non-`None` row in `repositories.values()`: when `row.source == "registry"`,
    `row.aifactory_project_id in listed` and
    `(row.connection_id, row.project.casefold())` is not in `listed[row.aifactory_project_id]`,
    set `row.aifactory_project_id = None`.
- The existing loop relinks a moved repository in the same pass (`_link_project` links a row
  whose link is `None`). No new row, no delete, no migration.
- Fail closed: a listed repository that does not match now is unlinked too; grants-mode users
  cannot see a `None` project (`CardAccess._allows`), and it is relinked when it matches again.
- Unchanged: `source == "manual"` rows; rows of archived projects; rows of projects absent
  from the snapshot or with an over-long id; cards (they keep their own `project_id`).
- This amends #574 spec D2 only for registry-made rows of a still-active project.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 After a registry refresh, a registry repository that an active project in the snapshot no longer lists is not visible to that project's members | new test test_registry_repository_that_leaves_an_active_project_is_unlinked in tests/test_reconcile.py, red before the change | pre-merge |
| O2 After a registry refresh, a registry repository moved from project p to project q is visible to q's members and not to p's, on the same row | new test test_registry_repository_moved_to_another_project_is_relinked in tests/test_reconcile.py, red before the change | pre-merge |
| O3 Hand-made rows, and rows of archived projects or projects absent from the snapshot, keep their link as today | new test test_manual_and_archived_project_rows_keep_their_link plus the existing test_registry_repository_stays_listed_when_its_project_leaves_the_snapshot | pre-merge |

## Steps

1. `tests/test_reconcile.py` (after line 396's test) and `apps/backend/cfactory/reconcile.py:107-121`: first add the three tests named above with the file's `store` fixture, `_project` and `_repo` helpers and `store.apply_registry`, and record the red run of the first two; then add the unlink pass → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_reconcile.py -q` (all pass) and `ruff check apps/backend/cfactory/reconcile.py tests/test_reconcile.py`.
   - O1 test: apply `[_project("p", _repo("acme/a"), _repo("acme/b"))]`, then `[_project("p", _repo("acme/a"))]`; row `acme/b` has `aifactory_project_id is None`, `source == "registry"`, and `CardAccess(mode="grants", roles={"p": "viewer"}).project_visible(row.aifactory_project_id)` is False; row `acme/a` is still linked to `p`.
   - O2 test: apply `[_project("p", _repo("acme/a"))]`, then `[_project("p"), _project("q", _repo("acme/a"))]`; one row, same id, linked to `q`; a q viewer sees it, a p viewer does not.
   - O3 test: a `store.create_repository(...)` manual row linked to `p` and not listed by `p`, and a registry row whose project comes back `archived=True` without it, both keep their link.
   Deps: none
   Traps: CodeQL flags assert-with-side-effects in tests (call first, assign, then assert); the mypy ratchet covers `reconcile.py` (run `mypy` as CI does if the venv has it); check `CardAccess`'s real constructor fields in `apps/backend/cfactory/access.py` before using them; a create-connection call is needed before `apply_registry` does anything (`store.create_connection(GitConnectionCreate(provider="github"))`).
   Skills: none
2. `spec/2026-11-23-574-cards-target-projects.md` D2 (line 37 on): add one sentence under the "never edit a link" rule: registry-made rows of a still-active project that stops listing them are unlinked, see `spec/2026-12-19-642-registry-unlink-departed-repos.md` → verify by `grep -n 2026-12-19-642 spec/2026-11-23-574-cards-target-projects.md`.
   Deps: none
   Traps: none
   Skills: none

## Post-merge

None. No deploy in this task; the change takes effect with the next regular CFactory release.

## Tests

- `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest tests/test_reconcile.py -q` → all pass, three new tests included.
- `ruff check apps/backend/cfactory/reconcile.py tests/test_reconcile.py` → clean.

## Rollback

Revert the PR. Rows already unlinked are relinked by the old code on the next refresh
(it links rows whose `aifactory_project_id` is `None`) if their project still lists them.

## Deviations

From plan review (step 1):

- `update_repository` (`apps/backend/cfactory/cards.py`) sets `source = "manual"` when
  `aifactory_project_id` changes, so an admin's re-point is not reverted by the next refresh.
  Test: `test_admin_repoint_of_a_registry_row_survives_refresh`.
- Risk accepted: fail closed also hides a registry row when its project lists it but it does
  not match now, including a persistent `ambiguous` (second root connection on one host). The
  admin removes the extra connection; the row relinks on the next refresh. Test:
  `test_listed_repository_that_does_not_match_now_is_unlinked_then_relinked`.
- Tests run with `PYTHONPATH=apps/backend <main clone>/apps/backend/.venv/bin/pytest` (the
  worktree has no venv).
- `updated_at` is not bumped on unlink (matches `_link_project`).

## Evidence

## Review triage

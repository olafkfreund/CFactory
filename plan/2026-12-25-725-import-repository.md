---
status: approved
issue: 725
tiers:
  1: "standard - local guard on stage dispatch and import binding, with regression tests"
  2: "standard - resolution rule mirrored in the frontend, four files, with tests"
  3: "light - one guide section"
  4: "light - reruns the recorded model, no code"
reviewers:
  - agy (plan)   # second provider checks the refusal rule against real repository setups
  - agy (diff)   # independent check that no legitimate card is refused
files:
  - apps/backend/cfactory/git_config.py
  - apps/backend/cfactory/issue_import.py
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_scope.py
  - apps/backend/cfactory/card_intake.py
  - tests/test_import_repository.py
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/cards.test.tsx
  - apps/frontend-web/src/projectMounted.test.tsx
  - docs/guides/github-card-sync.md
  - verify/ledger.tsv
  - verify/history.tsv
  - plan/2026-12-25-725-import-repository.md
dependencies: []
---

# Plan: a card is never built in a repository its issue did not come from

CFactory, branch off `dev`. The PR says `Closes #725`. No changelog in this repo.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The claim holds on `dev`. `POST /api/cards/import?project=acme/website` (or
`cfactory_import_cards`) with `acme/website` not registered reads the issues
through the default repository's connection. `import_issues` then stores the
default repository's `repository_id` and AIFactory project on every new card.
Stage dispatch takes `repo` and `project_id` from that repository and the issue
number from `issue_ref`, so `code` on `acme/website#12` builds "issue 12" in
`acme/product`.

There is a second half. An unbound card resolves by the path in `issue_ref` and,
when nothing matches, falls back to the default
(`CardStore.resolve_repository`). So not storing the id is not enough: dispatch
must refuse.

Today write-back reaches the right issue. Sync, comments and description writes
use `IssueRef.project` on the connection of the card's repository. The fix changes
that connection for unbound cards; see Known limits.

## Proposed outcome

- **O1.** An import from an unregistered project binds its cards to no
  repository and no AIFactory project.
- **O2.** `plan`, `code` and `test` are refused for a card whose issue is not in
  the repository it resolves to, including cards already bound wrongly. Nothing
  is sent upstream.
- **O3.** The card editor says so.

## Design

- `CardStore.resolve_repository` finds the issue's repository better, so fewer
  cards are refused: an exact path first, then the same path in another letter
  case, then `intake_project` when one repository (or the default) names it.
  `card_scope.effective_repository_id` treats those paths as naming the
  repository too. Exact matches resolve as before.
  An import of such a path (another letter case, or a non-default repository's
  intake project) therefore now reads through that repository's connection, not
  the default's, and with project grants needs `member` on its project.
- `git_config.owns_project(target, project)`: true when `project`, in any letter
  case, is the target's repository path, or its issue side's work-item or intake
  path. Spaces around `project` are ignored, as `resolve_repository` ignores
  them. A target that names no path owns everything, so an unconfigured tenant
  behaves as before.
- `issue_import.import_issues`: when the resolved repository does not own the
  imported project, pass `repository_id=None` and `project_id=None` to
  `_import_one`. This also covers `repository_id=A&project=B`. The access checks
  stay as they are (grants mode already refuses such an import with 422).
- `card_intake._repository_refusal(card, target)`: a `StageRefusal` with code
  `issue_repository_not_registered`. Applied in three places:
  `dispatch_card` (card goes to `blocked`, as for a missing project),
  `dispatch_stage` (joined to the `refuse_reason` line), and `start_sequence`
  before anything is queued.
- An unbound card resolves by path, so registering the repository later lifts
  the refusal with no data change (not with project grants; see Known limits). A
  card the ready-card intake refused is `blocked` and must be moved back to ready.
- Accepted: changing a repository's path, intake project or work-item project
  refuses the cards already imported from the old value. The data cannot tell
  this from a wrong binding. Setting the value back lifts it; the message and
  the guide say so.
- Frontend: `issueRepositoryUnregistered` in `cards.ts` mirrors the rule from the
  git connections the Backlog already loads (same trimming and letter case). The
  card editor adds one line: "Not this issue’s repository" for a bound card, and
  "No registered repository for this issue" for a card with none, whose
  "Repository:" field shows the issue's own path.
- #713, #715, #716 and #717 also change `card_intake.py`. The change there is
  one helper and three call sites; rebase keeps both.

Not changed: the code of `git_target_for_card`, sync and write-back. Refusing
there would stop the issue itself from syncing. Their result can change, because
unbound cards and the new path matching feed them (Known limits). `cards.py` and `card_scope.py` get the small
matching change above; `card_intake.py` stays at one helper and three call sites.

Known limits, stated in the guide:

- `issue_ref` records no host. A newly unbound card syncs, comments and closes
  through the connection its path resolves to, else the default's. Before, its
  `repository_id` held it on the connection it was read from. Until the project is
  registered, moving the default to another host or account redirects or breaks
  this. The new case and intake matching can also change the connection of an
  existing unbound card. A stored host would need a schema change; not done here.
- Cards already imported from an intake project two repositories share, neither
  the default, are refused until one of the two is made the default. A re-import
  does not bind them. The refusal message still says to register the project.
- With project grants enabled after an unbound import, the card has no project
  and stays refused for everyone, org admins included.

- A stage already queued on a wrongly bound card stays `queued` (`_advance`
  does not write a refusal). A running stage still finishes.
- Project-filtered boards list an unbound card under the default repository's
  project (`filterCardsForProject`), also after its repository is registered.
- A tenant configured only by environment variables gets no editor warning.
- In grants mode an import typed in another case still fails the access check,
  as before; type the path as registered.

## Cards already imported wrongly

They can be recognised. There is no stored issue URL, only `issue_ref`
(`path#number`): a card is wrong when that path is none of its repository's
paths. They are not repaired:

- `issue_ref` does not record the host, and a repository whose path was edited
  in Settings looks the same as a wrong binding.
- A card with an issue cannot be moved (`target_locked`), and import skips a
  deleted card.

So they are reported: the stage refusal names the card, the issue and the
repository, and the card editor shows the same. After the merge the manager
reads `cfactory_list_cards` and `cfactory_list_git_repositories`, changing
nothing, and gives the owner the list of mismatched cards with their stage
state, privately. This repository is public, so #725 gets no card or repository
names, at most a count. The list covers only the tenant of the MCP key.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Import binds nothing for an unregistered project | `test_unregistered_import_is_not_bound_and_every_stage_is_refused`, `test_repository_id_with_another_project_is_not_bound` | pre-merge |
| O2 `plan`, `code` and `test` refused, legitimate cards not | the other tests in `tests/test_import_repository.py`; `test` in `test_a_card_already_bound_to_the_default_is_refused` | pre-merge |
| O3 The editor says so | `issueRepositoryUnregistered (#725)` in `cards.test.tsx`; `says when a card's issue is not in its repository` (bound and unbound) in `projectMounted.test.tsx` | pre-merge |

## Steps

1. Backend. Add `tests/test_import_repository.py` and see seven of its eleven tests
   fail. Then change the matching in `cards.py` and `card_scope.py`, add `owns_project` to `git_config.py`, use it in
   `issue_import.py`, and add `_repository_refusal` and its three call sites to
   `card_intake.py`. `start_sequence` needs `PLR0911` in its `noqa`.
   Verify: the new tests, `test_issue_import.py`, `test_card_intake.py`,
   `test_card_stage_actions.py`, `ruff check`.
   Deps: none
   Traps: `intake_project` and a mixed connection's `work_item_project` are the
   repository's own; the tests keep them so. The four that pass before the fix guard
   against refusing too much.
   Skills: none
2. Frontend. The helper, the editor line and five tests.
   Verify: `npx vitest run src/cards.test.tsx src/projectMounted.test.tsx`,
   `npx tsc --noEmit`.
   Deps: none
   Traps: none
   Skills: none
3. Guide: a section "Which repository an imported card belongs to" in
   `docs/guides/github-card-sync.md`.
   Verify: read the section against O1 to O3.
   Deps: 1
   Traps: none
   Skills: none
4. Rerun `model-cfactory-card-lifecycle` (`factory verify run`, never by hand)
   so the ledger matches the new `card_intake.py`.
   Verify: `pytest tests/test_card_lifecycle_model.py`.
   Deps: 1
   Traps: three `test_gate_*` tests fail as "stale" until this step. Rerun it
   again after any rebase that changes a file in the
   ledger row (`card_intake.py`, `cards.py`, `models.py`, `status_taxonomy.py`
   among them).
   Skills: none

## Tests

`pytest -o "pythonpath=apps/backend tests"` with a temporary `HOME`; no xdist.
Run every `tests/test_*.py` that mentions card intake, import or `/api/cards`.

## Rollback

Revert the PR. No schema change. Cards imported while the fix was live can have
no `repository_id`; after a revert they dispatch to the default repository again.
Do not run their stages then, or delete them first.

## Deviations

## Evidence

- 1 red: `pytest tests/test_import_repository.py` on dev → 8 failed, 4 passed
- 1: `pytest tests/test_import_repository.py` → 12 passed
- 1: `pytest tests` in four parts → 2757 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, fails here on dev too)
- 2 red: `npx vitest run src/cards.test.tsx src/projectMounted.test.tsx` on dev → 5 failed, 136 passed
- 2: `npx vitest run`, `npx tsc --noEmit`, `npm run lint` and `npm run build` in apps/frontend-web → 389 passed, 0 errors
- 3: docs/guides/github-card-sync.md
- 4: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_import_repository.py` → 12 passed
- O2: `pytest tests/test_import_repository.py` → 12 passed
- O3: `npx vitest run src/cards.test.tsx src/projectMounted.test.tsx` → passed within the 389

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 `test` stage refusal never tested => fixed (tests/test_import_repository.py, test_a_card_already_bound_to_the_default_is_refused now asserts TEST is refused on a card with a finished code stage; plan O2 row names it)
- agy-plan r1 F2 step 2 tiered light but is standard => fixed (plan/2026-12-25-725-import-repository.md, tiers 2)
- agy-plan r1 F3 editor warning contradicts itself on an unbound card => fixed (apps/frontend-web/src/BacklogView.tsx says 'No registered repository for this issue' when repository_id is null; both cases in projectMounted.test.tsx; plan Design)
- agy-plan r1 F4 refusal does not strip the issue path as resolve_repository does => fixed (apps/backend/cfactory/git_config.py owns_project strips; the frontend mirror in cards.ts trims; test_spaces_around_the_issue_path_do_not_refuse_the_card and a line in cards.test.tsx; plan Design)
- agy-diff r1: 2 findings
- agy-diff r1 F1 effective_repository_id has no test for letter case or the intake project => fixed (tests/test_import_repository.py::test_an_unpinned_card_is_attributed_like_dispatch_resolves_it)
- agy-diff r1 F2 the page and the server differ for an issue reference that ends in "#" => rejected: import and sync never write such a reference, and the server decides

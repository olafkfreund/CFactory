---
status: approved
issue: 743
tiers:
  1: "standard - local board filtering logic with regression tests that fail on the old code"
  2: "light - one guide paragraph"
reviewers:
  - agy (plan)   # outside check of the ownership rule before approval
  - agy (diff)   # independent check of the diff against this plan
files:
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/projectRoute.ts
  - apps/frontend-web/src/projectRoute.test.ts
  - apps/frontend-web/src/projectMounted.test.tsx
  - apps/frontend-web/src/useDashboard.ts
  - apps/frontend-web/src/App.tsx
  - apps/frontend-web/src/PlanningBoard.tsx
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/api.ts
  - apps/backend/cfactory/git_config_ops.py
  - tests/test_card_access.py
  - docs/guides/planning-board.md
  - plan/2026-12-25-743-cards-without-repository.md
dependencies: []
---

# Plan: a card is on a project's board only when it belongs to it (#743)

## Why

The fault is confirmed by tests that fail on `eec7163`.

`apps/frontend-web/src/projectRoute.ts` places a card by
`project_id`, else `repository_id`, else the tenant's default repository. For a
card with an empty `repository_id` and an issue this is wrong twice:

- The server stamps `project_id` from `resolve_repository`, which falls back to
  the default (`cards.py`, `project_id_for_card_create`). So a card whose issue
  is in no registered repository is on the default project's board. #725 refuses
  its stages there.
- A card created before its issue's repository was registered keeps the
  default's `project_id`, and stays on the default board afterwards.

Work items follow the same owner rule, so the pipeline has the same fault.

## Proposed outcome

- **O1.** A card with an issue in no registered repository, whose stored project
  is empty or the default repository's (the fallback), is on no project's board,
  and its work item is not attributed to the default project through it. This
  holds for a user who sees every repository.
- **O2.** It stays under All projects, marked "No registered repository".
- **O3.** An unpinned card whose issue's repository is known is on the board of
  that repository's project. Cards with no issue, and cards with a
  `repository_id`, are placed as today and get no mark.
- **O4.** A user with limited access (project grants) never sees "No registered
  repository", and no card leaves a board for them on that ground.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- One owner rule in `projectRoute.ts` (`cardOwner`), used for cards, work items
  and the chip (`isStrayCard`). It applies when `repository_id` is empty, the
  card has an issue and a repository resolves:
  - the issue is in that repository: the owner is its `aifactory_project_id`,
    else its id. This is the key the server groups projects by. The id alone is
    not enough: a registry project can leave a bound repository out of
    `repository_ids`, and the card would be on no board.
  - it is not (`issueRepositoryUnregistered`, #725), the repository list is
    complete, and `project_id` is empty or the default repository's
    `aifactory_project_id`: no owner.
  - otherwise: `project_id`, `repository_id`, default, as today. A project other
    than the default's was not put there by the fallback, and its repository may
    only be hidden from this user.
- The client cannot tell a hidden repository from a missing one. So the
  git-connections response says `restricted` (`CardAccess.restricted`, the same
  flag that filters the list; `list_git_connections`, REST and MCP). One added
  field, default `false` in the schema; no new route or setting.
- The Backlog edit form has its own "No registered repository for this issue"
  line (#725, `BacklogView.tsx`, `targetFields`). With a partial list it and
  "Not this issue's repository" show only when the card is pinned to a
  repository the user can see, where the client's answer is exact.
- The resolution is the one already inside `issueRepositoryUnregistered`, moved
  to `issueCardRepository`. It now picks as the server does: an exact-case path
  first, then the default when two repositories hold the same path.
- "One place" is the existing All projects view. A chip on the card (Backlog and
  Planning) names the fault, and the guide gives the remedy.
- A card with no owner does not vote in the work item's owner. The item's own
  service repository decides, as for an item with no card.
- No repository registered, or connections not loaded: nothing changes.

Rejected:

- Changing the stored `project_id` or `repository_id` on the server: it is the
  authorization field, and existing rows would need a data migration.
- A new "Unassigned" view or filter: All projects already lists every card.
- Hiding every card with an empty `repository_id` from the default: hand-made
  cards without an issue build in the default by design.

Limits:

- For an unpinned card whose issue's repository is known, the board follows the
  issue even if `project_id` says otherwise (including one set by an org admin).
  The server's access checks still use `project_id`; this changes only where an
  allowed user sees the card.
- A user with limited access gets no mark and no removal, even for a repository
  that really is missing: the card stays where it is today, and #725 refuses its
  stages. An org admin sees the mark.
- For such a user the issue's repository is looked up in the visible ones only,
  so two connections holding one path can place the card on the visible one's
  board. It stays under All projects.
- A card whose stored project is not the current default's and whose issue is in
  no registered repository stays on that project, without a mark, as today. This
  includes a card stamped by a former default (the default changed, or its
  `aifactory_project_id` was edited): the client cannot tell where a stamp came
  from. #725 still refuses its stages.
- MCP per-repository rollups and anomalies are unchanged. On a one-repository
  tenant they still count a stray card for that repository
  (`card_scope.effective_repository_id`). A follow-up if it matters.
- The compact Done column shows no mark.
- Until the connections load (and if they fail to load), Planning, Backlog and
  Pipeline show the old placement and no mark.
- Planning and Pipeline read the connections when the page loads. After the
  repository is registered they keep the old answer until a reload (the Backlog
  refetches). The guide says to reload.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 stray card on no project board | test "keeps a card with an unregistered issue off the project board (#743)" | pre-merge |
| O1 its work item is not the default's | test "does not attribute a stray card's work item to the default project" | pre-merge |
| O1 wired into the app's Planning and Pipeline | test "hands the connections to the app's planning and pipeline views (#743)" | pre-merge |
| O1 no notification for a stray card's live failure | test "sends no notification for a stray card's live failure on the default project (#743)" | pre-merge |
| O1 wired into the Backlog; O3 hand-made card stays and is unmarked, Planning and Backlog pages | test "keeps a card with an unregistered issue off the project board (#743)" | pre-merge |
| O4 no false mark | tests "never calls a card stray for a user with limited access", "gives a user with limited access no 'No registered repository' mark (#743)" | pre-merge |
| O4 the response says the list is partial | `test_registry_catalog_and_repository_reads_obey_grants_over_rest_and_mcp` | pre-merge |
| O2 listed and marked under All projects | test "keeps a card with an unregistered issue off the project board (#743)" | pre-merge |
| O3 issue's repository wins; no card vanishes | tests "shows a card only on the board of its issue's repository", "keeps a card on its project when the project does not list the repository" | pre-merge |
| O3 other projects and pinned cards unchanged | tests "keeps a card stamped for a project other than the default's", "places a pinned card as before and gives it no stray mark" | pre-merge |

## Steps

1. Frontend, in `apps/frontend-web/src/`, and one backend field.
   - `cards.ts`: add `issueCardRepository(connections, card)`, taken from the
     body of `issueRepositoryUnregistered` (undefined with no connections, no
     issue or no repository; exact case first, then the default wins a path
     tie). Keep
     `issueRepositoryUnregistered` on top of it; accept undefined connections.
   - `projectRoute.ts`: add `cardOwner` and `ownedBy`; use them in
     `filterCardsForProject` and `filterWorkItemsForProject`, both with a new
     optional last argument `connections`. Export `isStrayCard`. In the work-item loop skip a card
     whose owner is undefined.
   - `useDashboard.ts`: pass `connections` to both work-item filter calls (keep
     it in `scopeRef` and the `useMemo` deps) and return it. `App.tsx`: hand it
     to `PlanningBoard`.
   - `api.ts`: `GitConnectionsSchema` takes `restricted`, default `false`.
     `apps/backend/cfactory/git_config_ops.py`: `list_git_connections` sends
     `access.restricted`. `tests/test_card_access.py` asserts it.
   - `PlanningBoard.tsx`, `BacklogView.tsx`: pass `connections` to the card
     filter and `unregistered={isStrayCard(card, connections)}` to `CardBody`.
   - `BacklogView.tsx`, `targetFields`: with `connections.restricted`, no
     repository warning unless `issueCardRepository` returns the card's own
     `repository_id`.
   - `CardParts.tsx`: `CardBody` takes `unregistered` and shows a `card-chip`
     "No registered repository" in the full (not compact) layout.
   - Tests: a `describe` in `projectRoute.test.ts` and four mounted tests in
     `projectMounted.test.tsx` (one renders `<App />`).
   -> verify by `cd apps/frontend-web && npm ci && npx vitest run && npx tsc --noEmit && npx eslint . --max-warnings 239 && npm run build`, and
   `pytest tests/test_card_access.py tests/test_git_multi_connection.py tests/test_board_parity.py -o pythonpath=apps/backend`
   Deps: none
   Traps: the worktree has no `node_modules`. #731 (merged, `35d1f3d`) is on
   `origin/dev`; rebase first. The patch applies and passes there.
   Skills: none
2. `docs/guides/planning-board.md`, in "What happens to a card that names no
   repository": say where such a card is listed, the chip and the remedy (register,
   then reload). The
   repo has no changelog.
   -> verify by `git diff --stat docs/guides/planning-board.md`
   Deps: 1
   Traps: none
   Skills: none

## Tests

`cd apps/frontend-web && npx vitest run`: all pass.

Tried in a scratch copy of `0d28ace` (the branch with `origin/dev` merged). The
new tests on the old code: `projectRoute.test.ts` and `projectMounted.test.tsx`
12 failed, 63 passed (the mounted limited-access test fails there on the edit
form's #725 line); `test_card_access.py` 1 failed (`restricted` missing), 65 passed. With the
change: vitest 407 passed, `tsc` clean, eslint 0 errors and 238 warnings (limit
239), build passed, the three backend files 118 passed. Removing the Backlog
filter, either view's chip, the live-event filter's `connections` or the
limited-access guard (board rule or edit form) each fails a test.

## Rollback

Revert the commit. No data change; the only API change is one added response field.

## Deviations

## Evidence

- 1 red: `npx vitest run src/projectRoute.test.ts` with dev's page → 8 failed, 4 passed
- 1 red: `pytest tests/test_card_access.py` with dev's code → 1 failed, 65 passed
- 1: `npm test` → 407 passed; typecheck, lint (238 warnings, limit 239) and build pass
- 1: `pytest tests` in four parts → 2856 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on this computer without the change too)
- 1: `ratchet_lint (ruff, mypy) and dump_api_contract --check` → no regression, up to date
- 2: 75668c6
- O1: `npx vitest run src/projectMounted.test.tsx` → passed
- O2: `npx vitest run src/projectMounted.test.tsx` → passed
- O3: `npx vitest run src/projectRoute.test.ts src/projectMounted.test.tsx` → passed
- O4: `npx vitest run src/projectMounted.test.tsx` and `pytest tests/test_card_access.py` → passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 no named test fails if BacklogView drops connections or the chip => fixed (plan/2026-12-25-743-cards-without-repository.md: Done when names the Backlog page test; apps/frontend-web/src/projectMounted.test.tsx also checks the hand-made card stays and only the stray card is marked; removing the Backlog filter or chip fails it)
- agy-plan r1 F2 issueCardRepository does not compare repository.tenant_id with card.tenant_id => rejected: the server resolves the same way. The unscoped single-tenant CardStore reads repositories as tenant 'default' (cards.py repositories()) for every row, so a client filter would differ from the server's rule. A leftover other-tenant row stays listed under All projects
- agy-plan r1 F3 live-event filter untested; skipping owner===undefined changes no-issue items with no default => fixed (apps/frontend-web/src/projectMounted.test.tsx: notification test, fails without the filter's connections). Second half rejected: cardOwner ends in '?? defaultRepoId ?? null', so a non-stray card never returns undefined and the skip is not taken
- agy-plan r1 F4 Planning and Pipeline also show the old placement before connections load => fixed (plan/2026-12-25-743-cards-without-repository.md: Limits)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the test for a path in two repositories passes on the old code => fixed (apps/frontend-web/src/projectRoute.test.ts)
- agy-diff r1 F2 a phrase is doubled in a comment => fixed (apps/frontend-web/src/projectRoute.ts)

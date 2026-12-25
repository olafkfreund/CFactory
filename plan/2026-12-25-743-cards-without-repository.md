---
status: draft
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
  and its work item is not attributed to the default project through it.
- **O2.** It stays under All projects, marked "No registered repository".
- **O3.** An unpinned card whose issue's repository is known is on the board of
  that repository's project. Cards with no issue, and cards with a
  `repository_id`, are placed as today and get no mark.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- One owner rule in `projectRoute.ts` (`cardOwner`), used for cards, work items
  and the chip (`isStrayCard`). It applies when `repository_id` is empty, the
  card has an issue and a repository resolves:
  - the issue is in that repository: the owner is its `aifactory_project_id`,
    else its id. This is the key the server groups projects by. The id alone is
    not enough: a registry project can leave a bound repository out of
    `repository_ids`, and the card would be on no board.
  - it is not (`issueRepositoryUnregistered`, #725), and `project_id` is empty
    or the default repository's `aifactory_project_id`: no owner.
  - otherwise: `project_id`, `repository_id`, default, as today. A project other
    than the default's was not put there by the fallback, and its repository may
    only be hidden from this user.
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
- The client gets only the repositories the user may see. A card stamped with
  the default's project whose issue is in a hidden repository leaves the default
  board and is marked, though the repository is registered. The guide and the
  chip's title say to ask for access.
- A card whose stored project is not the current default's and whose issue is in
  no registered repository stays on that project, without a mark, as today. This
  includes a card stamped by a former default (the default changed, or its
  `aifactory_project_id` was edited): the client cannot tell where a stamp came
  from. #725 still refuses its stages.
- MCP per-repository rollups and anomalies are unchanged. On a one-repository
  tenant they still count a stray card for that repository
  (`card_scope.effective_repository_id`). A follow-up if it matters.
- The compact Done column shows no mark.
- Before the connections load, a Backlog project page can briefly show the old
  placement.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 stray card on no project board | test "keeps a card with an unregistered issue off the project board (#743)" | pre-merge |
| O1 its work item is not the default's | test "does not attribute a stray card's work item to the default project" | pre-merge |
| O1 wired into the app's Planning and Pipeline | test "hands the connections to the app's planning and pipeline views (#743)" | pre-merge |
| O2 listed and marked under All projects | test "keeps a card with an unregistered issue off the project board (#743)" | pre-merge |
| O3 issue's repository wins; no card vanishes | tests "shows a card only on the board of its issue's repository", "keeps a card on its project when the project does not list the repository" | pre-merge |
| O3 other projects and pinned cards unchanged | tests "keeps a card stamped for a project other than the default's", "places a pinned card as before and gives it no stray mark" | pre-merge |

## Steps

1. Frontend, in `apps/frontend-web/src/`.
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
   - `PlanningBoard.tsx`, `BacklogView.tsx`: pass `connections` to the card
     filter and `unregistered={isStrayCard(card, connections)}` to `CardBody`.
   - `CardParts.tsx`: `CardBody` takes `unregistered` and shows a `card-chip`
     "No registered repository" in the full (not compact) layout.
   - Tests: a `describe` in `projectRoute.test.ts` and two mounted tests in
     `projectMounted.test.tsx` (one renders `<App />`).
   -> verify by `cd apps/frontend-web && npm ci && npx vitest run && npx tsc --noEmit && npx eslint . --max-warnings 239 && npm run build`
   Deps: none
   Traps: the worktree has no `node_modules`. #731 (merged, `35d1f3d`) is on
   `origin/dev`; rebase first. The patch applies and passes there.
   Skills: none
2. `docs/guides/planning-board.md`, in "What happens to a card that names no
   repository": say where such a card is listed, the chip and the remedy. The
   repo has no changelog; the API is unchanged.
   -> verify by `git diff --stat docs/guides/planning-board.md`
   Deps: 1
   Traps: none
   Skills: none

## Tests

`cd apps/frontend-web && npx vitest run`: all pass.

Tried in a scratch copy of `eec7163` before this plan: on the old code 8 of the
new tests failed and 63 passed (`projectRoute.test.ts`,
`projectMounted.test.tsx`); with the fix the full suite passed (402), `tsc` was
clean, eslint had no errors and 238 warnings (limit 239), and the build passed.
Removing the `App.tsx` or `useDashboard.ts` page-list wiring, the pinned-card
guard, the no-vote rule, the project key, the default-project condition, the
path tie or the Planning chip each fails a test. The live-event filter's
`connections` in `useDashboard.ts` has no test of its own.

The exact-case test was added after that run. With it the full suite passes
(403), `tsc` is clean, eslint has 238 warnings and the build passes.

## Rollback

Revert the commit. No data or API change.

## Deviations

## Evidence

## Review triage

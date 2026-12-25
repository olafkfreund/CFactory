---
status: approved
issue: 714
tiers:
  1: "standard - new refetch trigger in the browser, with regression tests"
  2: "light - one guide paragraph"
reviewers:
  - agy (plan)   # second provider checks which changes reach the feed
  - agy (diff)   # independent check of the refetch and the optimistic move
files:
  - apps/frontend-web/src/useDashboard.ts
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/App.tsx
  - apps/frontend-web/src/PlanningBoard.tsx
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/projectMounted.test.tsx
  - docs/guides/planning-board.md
  - plan/2026-12-25-714-board-follows-feed.md
dependencies: []
---

# Plan: the board re-reads its cards when the feed says a stage changed

CFactory, branch off `dev`. The PR says `Closes #714`.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The Planning board and the Backlog read the cards on mount, filter change,
reconnect and **Refresh**. A `workitem` feed message updates work items only.
After a stage finishes or fails, the board keeps showing `in_progress` and
`dispatched`. Reproduced: nine tests in `projectMounted.test.tsx` fail on the
`dev` sources.

## Proposed outcome

- **O1.** An open board or backlog shows a finished or failed stage without
  **Refresh** and with no loading text. The feed causes at most one card read a
  second.
- **O2.** A feed read never disturbs an open card form, never undoes what the
  user just did, and never cancels a read the user asked for.

## Design

Frontend only. The feed gains no message and no field, so it reveals nothing new
to any tenant (#709, #710). The cards come from the authenticated card list.

How a card change reaches an open board:

| How the card changed | Feed message | Read by |
|---|---|---|
| Completion event (`/api/events`, upstream WS) | `workitem`, sent after the card is written | the message |
| Progress poll settles a stage or a stop | none at that moment: the work item changes on the first listing, the card 10 minutes later (`_POLL_GRACE`) | the 30 s read |
| Another person's move, MCP, issue sync or import, a late card write | none | the 30 s read |
| Own run, stop, move, import | none needed: the answer updates the board | unchanged |

No backend change. A card message would have to be sent from every card write
path, `card_intake.py` included (#717 works there), with its own tenant filter.

- `useDashboard` raises a new `cardsTick` on every `workitem` message and every
  30 s while the feed is set up, at most once a second (a trailing throttle, so a
  busy feed cannot starve it). Not `tick`: that reloads settings, projects and
  sync state too.
- `useCards(filters, reloadSignal, feedSignal = 0, hold = false)` handles the
  signal in its own effect, apart from the loud read. It re-reads cards and
  pending issue states, shows no loading state and no error, and on failure keeps
  both as they are.
- A feed read does not start while a card read, move or run is in flight, or
  while `hold` is set. It is owed and runs afterwards. An answer is dropped, and
  asked for again, if the user read, moved, ran or opened a form meanwhile.
- So no feed read lands during a PATCH, and the existing whole-list rollback in
  `optimisticPatch` stays as it is.
- `BacklogView` passes `hold` while a form is open. With a status filter, a card
  that changes status leaves the list and would take its form with it.

Rejected: reuse `tick` (loading text on every message); compare `snapshot`
messages (the snapshot changes 10 minutes before a polled card does); refetch on
every `snapshot` (a card read every 3 s); poll only while a stage run is in
flight (more code, misses the other rows of the table); patch cards from the work
item in the browser (a second copy of the server's status mapping).

Known limits:

- A change with no `workitem` message shows up to about 31 s late.
- Each open tab reads the card list every 30 s, also when nothing changed.
- A cancelled read whose request hangs holds feed reads back until it ends.
- A card that changes column is remounted, so its open details close.
- Saving a form still sends the status it was opened with, as today.

## Done when

| Outcome | Proven by (describe "cards follow the live feed") | When |
|---|---|---|
| O1 a finished stage appears by itself | "refetches once for a burst", "re-reads under a steady stream", "re-reads on a slow interval", "shows no loading text" | pre-merge |
| O2 nothing the user does is lost | "keeps the cards ... read fails", "does not cancel a slow read", "drops a feed read sent before a move", "drops a feed read ... form opened", "holds the update", "keeps a feed update ... stage is being started", "keeps a feed update ... move is being saved" | pre-merge |

## Steps

1. Tests first, then the code. In `apps/frontend-web/src`:
   - `projectMounted.test.tsx`: add `describe("cards follow the live feed")`
     with the eleven tests named above. Several wait 1.1 s of real time for the
     throttle. `load()` in `useDashboard.ts` also calls `fetchCards`, with no
     argument.
   - `useDashboard.ts`: add state `cardsTick` and put it on `Dashboard`. In the
     feed effect, `cardsChanged()` starts a 1000 ms timer if none is pending,
     and the timer raises `cardsTick`. Call it on every `workitem` message and
     from a 30 000 ms `window.setInterval`. Clear both in the cleanup.
   - `cards.ts`: add the `feedSignal` and `hold` arguments, refs `owed`, `busy`
     and `changes`, and the separate feed effect described above. The loud list
     effect, `mutate` and `runStage` count themselves in `busy` and `changes`.
     Whatever ends last with `busy` at 0 and `owed` set raises a state counter,
     which runs the feed effect again. A cancelled loud read counts until its
     request ends, so it cannot leave `busy` raised.
   - `App.tsx`: pass `cardsSignal={cardsTick}` to `BacklogView` and
     `PlanningBoard`.
   - `PlanningBoard.tsx`: optional `cardsSignal` prop, passed to `useCards`.
   - `BacklogView.tsx`: optional `cardsSignal = 0` prop. Move the `editing`
     state above `useCards` and pass `editing !== null` as `hold`.
   - Do not run Prettier on these files: they are not formatted with it, and
     `format:check` does not cover them.
   → verify by `npm test` in `apps/frontend-web`
   Deps: none
   Traps: `npm run lint` has a warning ceiling of 239
   Skills: none
2. `docs/guides/planning-board.md`, section "Status write-back: the board is a
   live view": say when an open board re-reads the cards and that the Backlog
   waits for an open form.
   → verify by reading the section
   Deps: 1
   Traps: none
   Skills: none

## Tests

In `apps/frontend-web`, with a temporary `HOME`:
`npm ci --ignore-scripts --no-audit --no-fund`, then `npm run typecheck`,
`npm run lint`, `npm run format:check`, `npm run build`, `npm test`. All pass.

## Rollback

Revert the commit. No data, API or setting changes.

## Deviations

## Evidence

- 1 red: `npx vitest run src/projectMounted.test.tsx -t "live feed"` with the new tests on dev's code → 11 failed, 43 skipped
 10 failed | 1 passed | 43 skipped (54)
- 1: `npm test` in `apps/frontend-web` → 384 passed
- 1: `npm run typecheck`, `lint`, `format:check`, `build` → pass, 237 lint warnings (ceiling 239)
- 1: not counting a stage start as busy → "keeps a feed update that lands while a stage is being started" fails
- 1: a484de3d
- 2: docs/guides/planning-board.md
- O1: `npx vitest run src/projectMounted.test.tsx` → 54 passed
- O2: `npx vitest run src/projectMounted.test.tsx` → 54 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 owed reads may never be drained and a cancelled loud read may leak the counter => fixed (plan/2026-12-25-714-board-follows-feed.md); the code did both already, the plan now says how
- agy-plan r1 F2 interval test, reads that pass without the change, no test for a stage start => fixed (apps/frontend-web/src/projectMounted.test.tsx); the interval test already takes the 30 000 ms callback and the failure tests already assert that a read was sent
- agy-plan r1 F3 pending issue states need their own guard => rejected: the code skips them without a tenant and keeps them when their read fails
- agy-plan r1 F4 the read without arguments is in useDashboard, not the sidebar => fixed (plan/2026-12-25-714-board-follows-feed.md)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the test of a read in flight when a form opens passes without the change => fixed (apps/frontend-web/src/projectMounted.test.tsx)
- agy-diff r1 F2 stale comment about the sidebar and the number of red tests => fixed (apps/frontend-web/src/projectMounted.test.tsx); the count under Why is from the trial, the final count is in the evidence

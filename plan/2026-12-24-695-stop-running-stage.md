---
status: draft
issue: 695
tiers:
  1: "standard - new board control and client call, with a new click-through test"
  2: "light - one guide section"
reviewers:
  - agy (plan)   # second provider checks that the messages match what the backend answers
  - agy (diff)   # independent check of the control and its wiring
files:
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/PlanningBoard.tsx
  - apps/frontend-web/src/cardStop.test.tsx
  - docs/guides/planning-board.md
  - plan/2026-12-24-695-stop-running-stage.md
dependencies: []
---

# Plan: stop a running stage from the card

CFactory, branch off `dev`. The PR says `Closes #695`.

## Why

While a TEST stage is `dispatched`, sending the card again answers 409
`stage_already_running`. `POST /api/cards/{card_key}/actions/stop` exists, but
no part of the web UI calls it. So the board offers no way out.

What the stop does for a TEST stage, read from CFactory and TFactory `dev`
(TFactory was not run):

- CFactory relays `POST /api/tasks/{project}:{task}/stop` to TFactory
  (`card_intake._relay_stop`).
- TFactory stops the background planner of the ingested spec: `stopped`, or 202
  `stopping` when the planner has not unwound yet.
- While a verify Job runs or is being created, TFactory answers 409. CFactory
  answers `refused` / `upstream_refused` with TFactory's sentence, and the stage
  stays `dispatched`.
- When TFactory has no running task it answers 404. CFactory answers
  `stop_accepted` / `upstream_not_running`, and the stage stays `stopping`.

So the button helps a hung planner. It cannot stop a hung verify Job, and it
says so.

## Proposed outcome

- **O1.** A card with a running `code` or `test` stage has one Stop button. It
  asks for confirmation and then stops exactly that attempt.
- **O2.** The board shows what the stop answered. It says "stopped" only for
  `outcome: "stopped"`.

## Design

Frontend only. The backend route, its refusals and its audit are used as they
are; tests in `tests/test_card_stage_actions.py` already cover them.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- The button is in the card's stage-action group, for a stage that is
  `dispatched` or `stopping` and has a `run_id`. `stopping` allows the retry the
  backend allows.
- No button for `plan`. PFactory has no stop route, so a stop would only move the
  stage to `stopping` and leave it there.
- Confirmation is the inline two-step the Git settings already use
  ("Confirm stop" / "Keep running"). No modal.
- Every answer goes to the board's notice banner, then the card list is read
  again. The error banner is for a failed request only, because a reload clears
  it.
- The compact card (the Done column) gets no button; it has no stage actions.
- No backend change. TFactory's 202 `stopping` keeps being reported as
  `stopped`: TFactory states that the stop stands and discards a later plan.

Rejected: a Stop button for `queued` stages (not running); changing how stop
identity works (#584, waits for the owner).

Known limits: a hung verify Job cannot be stopped (TFactory refuses). A test
stage left `stopping` (a 404 or unconfirmed stop) is settled only by a `done` or
`failed` report, and is then recorded as `stopped` (card `blocked`), so the test
must be run again. A `stuck` report is ignored while `stopping`
(`card_intake._settle`, read from code), so that stage cannot be sent again,
although without the Stop it would have become `failed`. This behaviour is older
than this change; the button makes it reachable by a click. Fixing it needs
TFactory or #584 work.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 One confirmed Stop for a running code or test stage | cardStop.test.tsx "asks first, then stops exactly that attempt", "offers a stop for", "offers no stop for", "offers the same stop in the Backlog view", "cannot be pressed again" | pre-merge |
| O2 The answer is shown as it is | cardStop.test.tsx "shows an answer that is not a stop", "shows why a stop request failed" | pre-merge |

## Steps

1. The control. Add `apps/frontend-web/src/cardStop.test.tsx` first and see it
   fail. It renders `PlanningBoard` and `BacklogView` in JSDOM with the card reads mocked and
   `fetch` stubbed (as `projectMounted.test.tsx` does). Eleven cases: confirm and
   exact request body (with "Keep running" sending nothing); a refused and a
   `stop_accepted` answer; no button for `plan`/dispatched, `test`/done,
   `test`/queued; a button for `code`/dispatched and `test`/stopping; the
   Backlog view sends the stop; a 403 shows its `detail`; the button is disabled
   while the stop is being sent. Then:
   - `api.ts`: add `run_id`, `revision`, `repository_id` (optional) to
     `StageRunSchema`. Before `deleteCard`, add `StageStopResultSchema`
     (`outcome`: `stopped` | `stop_accepted` | `refused`; `reason` nullable;
     `detail` optional; loose) and `stopCardStage(cardKey, {stage, run_id,
     expected_revision, repository_id})` using `sendJson`.
   - `cards.ts`: add `stopNotice(cardKey, stage, result)` with one sentence per
     reason code (`upstream_not_running`, `upstream_unconfirmed`,
     `upstream_stop_unsupported`, `no_upstream_id`, `run_not_found`,
     `revision_mismatch`, `already_terminal`, `stop_in_progress`,
     `not_stoppable`); `detail` wins over the code. Lines:
     `KEY: test stopped`, `KEY: test was not stopped: <why>`,
     `KEY: stop of test is not confirmed: <why>`. Add `stopStage(card, stage)`
     to `useCards` and `CardsState`: parse the run with `StageRunSchema`, call,
     set the notice, bump `tick`; on a throw set the error.
   - `CardParts.tsx`: add `StopControl` (two-step, `card-btn card-btn--danger`,
     `aria-label` "Stop test of KEY", disabled while sending or `busy`), keyed by
     `run_id`; render it last in `CardStageActions`; pass an optional `onStop`
     through `CardBody`.
   - `BacklogView.tsx`, `PlanningBoard.tsx`: pass
     `onStop={(stage) => stopStage(card, stage)}` beside `onStage`.
   -> verify by the commands under Tests.
   Deps: none
   Traps: `npm run lint` allows 239 warnings (238 today); `api.ts` is under
   `format:check`.
   Skills: none
2. `docs/guides/planning-board.md`, after the `revision_mismatch` paragraph of
   "Dispatch receipt": add "Stopping a running stage from the board" with the
   three answers, when TFactory refuses, and why `plan` has no button. No
   OpenAPI or changelog change: the API does not change and the repo keeps no
   changelog. -> verify by reading it.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

With the owner's OK, file a follow-up issue for what stays unsolved: a hung
verify Job cannot be stopped, and a `stopping` test stage is not freed by a
`stuck` report or after a 404 stop. If the owner wants no follow-up, the PR says
`Refs #695` instead of `Closes #695`.

## Tests

In `apps/frontend-web`: `npm run typecheck`, `npm run build`, `npm run lint`,
`npm run format:check`, `npm test`. All pass. Without the source change, the
cases that need a Stop button fail ("Stop test" not found) and the three "no
stop" cases pass.

The unchanged backend behaviour the design relies on, from the repository root:
`pytest -o "pythonpath=apps/backend tests" tests/test_card_stage_actions.py
tests/test_board_parity.py`. All pass.

## Rollback

Revert the commit. No data or API change.

## Deviations

None yet.

## Evidence

## Review triage

---
status: approved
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

- The button is in the card's stage-action group. It shows for a `code` or
  `test` stage that is `dispatched` or `stopping` and has a `run_id`. `stopping`
  allows the retry the backend allows.
- No button for `plan`. PFactory has no stop route, so a stop would only move the
  stage to `stopping` and leave it there.
- Confirmation is the inline two-step the Git settings already use
  ("Confirm stop" / "Keep running"). No modal.
- The confirm step says "The stage may need to be run again." The confirm button
  points to that sentence with `aria-describedby`.
- The control is keyed by `run_id`, so a new attempt is asked about again.
- Every answer goes to the board's notice banner, then the card list is read
  again. The error banner is for a failed request only. As in `runStage`, an
  answer clears the old error and a failed request clears the old notice.
- The compact card (the Done column) gets no button; it has no stage actions.
- No backend change. TFactory's 202 `stopping` keeps being reported as
  `stopped`: TFactory states that the stop stands and discards a later plan.
- `Closes #695`. The issue's "Wanted" line asks for a Stop control for a running
  stage on the card, and this change adds it. The backend gap below is a
  follow-up.

What happens when TFactory answers 404 or cannot be reached (the guide says the
same):

- The stage stays `stopping`.
- It cannot be sent again.
- A `stuck` report is ignored.
- A late `done` report counts as `stopped`, and the card is `blocked`. A late
  `failed` report does the same.

After no answer, the user can press Stop again and may succeed.

Every answer of the stop route, read from `card_intake.stop_stage`,
`_reserve_stop` and `_relay_stop`:

- No reason, outcome `stopped`.
- `run_not_found`, `already_terminal`, `revision_mismatch`, `stop_in_progress`,
  `not_stoppable`: refused, nothing written.
- `upstream_stop_unsupported`, `no_upstream_id`, `upstream_not_running`,
  `upstream_unconfirmed`, `upstream_refused`: the relay's answer.

Each reason has one sentence in `stopNotice`. The factory's `detail` wins over
it. `upstream_refused` comes without `detail` when TFactory's 409 has no text, so
it has its own sentence too. HTTP errors (403, 404, 409) go to the error banner.

A `repository_id` of `null`, or a run without `revision`, is safe. The schema
uses `nullable().optional()` for `repository_id`, so a card with `null` parses.
The client sends `null` when it is missing. `stopStage` returns without sending
when `revision` is undefined. The backend writes `revision` with every `run_id`,
so this is only a guard for bad data. Each has a test.

Rejected: a Stop button for `queued` stages (not running); changing how stop
identity works (#584, waits for the owner).

Known limits: a hung verify Job cannot be stopped (TFactory refuses). A test
stage left `stopping` cannot be sent again until a `done` or `failed` report
arrives. Without the Stop, a `stuck` report would have made it `failed`. This
backend behaviour is older than this change; the button makes it reachable by a
click. Fixing it needs TFactory or #584 work.

## Done when

| Outcome | Proven by (cardStop.test.tsx) | When |
|---|---|---|
| O1 One confirmed Stop for a running code or test stage | "asks first, then stops exactly that attempt", "offers a stop for", "offers no stop for" (also without run_id), "offers the same stop in the Backlog view", "cannot be pressed again", "cannot be pressed or confirmed while the card is busy", "asks again when another attempt replaces the run", "sends a null repository", "sends nothing for a run without a revision", "warns before the confirm" | pre-merge |
| O2 The answer is shown as it is | "shows an answer that is not a stop", "says so when the factory refuses without a reason", "shows why a stop request failed", "drops the old notice", "drops the old error" | pre-merge |

## Steps

1. The control. Add `apps/frontend-web/src/cardStop.test.tsx` first and see it
   fail. It renders `PlanningBoard` and `BacklogView` in JSDOM with the card
   reads mocked and `fetch` stubbed (as `projectMounted.test.tsx` does). The
   busy and new-attempt cases render `CardStageActions` alone. Twenty cases, the
   ones named under "Done when". Then:
   - `api.ts`: add `run_id`, `revision` (both optional) and `repository_id`
     (`nullable().optional()`) to `StageRunSchema`. Before `deleteCard`, add
     `StageStopResultSchema` (`outcome`: `stopped` | `stop_accepted` |
     `refused`; `reason` nullable; `detail` optional; loose) and
     `stopCardStage(cardKey, {stage, run_id, expected_revision,
     repository_id})` using `sendJson`.
   - `cards.ts`: add `stopNotice(cardKey, stage, result)` with one sentence per
     reason code listed under Design; `detail` wins over the code. Lines:
     `KEY: test stopped`, `KEY: test was not stopped: <why>`,
     `KEY: stop of test is not confirmed: <why>`. Add `stopStage(card, stage)`
     to `useCards` and `CardsState`: parse the run with `StageRunSchema`, return
     if `run_id` or `revision` is missing, call, clear the error, set the notice,
     bump `tick`; on a throw clear the notice and set the error.
   - `CardParts.tsx`: add `StopControl` (two-step, `card-btn card-btn--danger`,
     `aria-label` "Stop test of KEY", the warning sentence on the confirm step,
     disabled while sending or `busy`), keyed by `run_id`; render it last in
     `CardStageActions`; pass an optional `onStop` through `CardBody`.
   - `BacklogView.tsx`, `PlanningBoard.tsx`: pass
     `onStop={(stage) => stopStage(card, stage)}` beside `onStage`.
   -> verify by the commands under Tests.
   Deps: none
   Traps: `npm run lint` allows 239 warnings (238 today); `api.ts` is under
   `format:check`. `cards.ts` and `CardParts.tsx` are not Prettier-clean on
   `dev`; do not reformat them whole.
   Skills: none
2. `docs/guides/planning-board.md`, after the `revision_mismatch` paragraph of
   "Dispatch receipt": add "Stopping a running stage from the board" with the
   warning, the three answers, when TFactory refuses, what happens on a 404 or
   no answer (the four points under Design), that a 404 from AIFactory for
   `code` means `stopped`, and why `plan` has no button. No OpenAPI or changelog
   change: the API does not change and the repo keeps no changelog.
   -> verify by reading it.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

File a follow-up issue for the backend part: after a TFactory 404 or no answer, a
`test` stage stays `stopping`, cannot be sent again, and ignores `stuck`. Also
note that a hung verify Job cannot be stopped.

## Tests

In `apps/frontend-web`, after `npm ci`: `npm run typecheck`, `npm run build`,
`npm run lint`, `npm run format:check`, `npm test`. All pass; `npm test` runs
353 tests in 24 files, 20 of them in `cardStop.test.tsx`.

Red, with only the test file added to `dev`:
`npx vitest run src/cardStop.test.tsx` gives 16 failed, 4 passed. The four that
pass are the cases that expect no Stop button.

The unchanged backend behaviour the design relies on, from the repository root:
`pytest -o "pythonpath=apps/backend tests" tests/test_card_stage_actions.py
tests/test_board_parity.py`. 86 pass.

## Rollback

Revert the commit. No data or API change.

## Deviations

None yet.

## Evidence

- 1 red: `npx vitest run src/cardStop.test.tsx` with the code of dev → 16 failed, 4 passed
- 1: b380135063
- 1: `npm test` → 353 passed
- 1: `npm run typecheck`, `npm run build`, `npm run format:check` and `npm run lint` → all exit 0, 238 warnings
- 2: docs/guides/planning-board.md
- O1: `npx vitest run src/cardStop.test.tsx` → 20 passed
- O2: `npx vitest run src/cardStop.test.tsx` → 20 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] high plan/2026-12-24-695-stop-running-stage.md:130-134: Step 2 omits the "worse off" stop failure modes from docs/guides/planning-board.md. Pressing Stop on a test stage  => fixed (d10fb24018)
- agy-plan r1 F2 [blocker] high plan/2026-12-24-695-stop-running-stage.md:62-63,110-123: `StageRunSchema` and `stopStage` do not account for `null` `repository_id` or missing `revision`. On the wir => rejected: the tried patch already accepts null and returns without a revision; the plan now says so
- agy-plan r1 F3 medium plan/2026-12-24-695-stop-running-stage.md:116-120: `stopNotice` omits the `upstream_refused` reason code. When an upstream factory returns 409 without a non-empty  => fixed (d10fb24018)
- agy-plan r1 F4 low plan/2026-12-24-695-stop-running-stage.md:121-123: `stopStage` does not state that it clears `error` on success and `notice` on throw, unlike `runStage` and `importIs => fixed (d10fb24018)
- agy-plan r2: 0 findings
- agy-diff r1: 1 finding
- agy-diff r1 F1 low `apps/frontend-web/src/cardStop.test.tsx:48,159-164`: `answer` is module-level mutable state that is never reset in `beforeEach`, and `"offers the same stop in the Ba => fixed (184386fd6c)

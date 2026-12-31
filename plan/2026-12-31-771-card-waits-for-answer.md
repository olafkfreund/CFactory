---
status: approved
issue: 771
tiers:
  1: "standard — the poll writes one more note on a stage, with regression tests"
  2: "light — one condition on a chip, with a test"
reviewers:
  - codex (plan)   # a provider other than the author
  - codex (diff)   # a provider other than the implementer
files:
  - plan/2026-12-31-771-card-waits-for-answer.md
  - apps/backend/cfactory/card_intake.py
  - tests/test_card_poll_settle.py
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/cardStop.test.tsx
  - verify/*
dependencies: []
---

# Plan: a card says that its build waits for an answer

## Why

A build that pauses with a question keeps the card on `code: dispatched` with no hint. In a real run it waited
for more than 90 minutes and nobody could see it on the board.

## Proposed outcome

- **O1.** While the build waits for an answer, also after the question expired, the code stage says
  "waits for you: answer the coder's question in AIFactory".
- **O2.** The note goes away when the build resumes. It never changes the stage's status or starts a stage.
- **O3.** The board shows the note on the code chip while the stage runs.

## Design

The poll that already reads the build writes the note: `human_review` with `review_reason == "needs_input"`, which
AIFactory keeps until the answer. A row from before this attempt was sent is not used (`_fresh`).

The note has its own field, `waits_for`. The stage's `detail` can already hold a warning, for example that the
chosen agent was not honoured, and must not be replaced.

Rejected: the `detail` text, as the plan stage does, for that reason. Rejected: reading the question's text onto the card. The work item already shows it.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the code stage says what it waits for | `tests/test_card_poll_settle.py` | pre-merge |
| O2 the note goes away and changes nothing else | `tests/test_card_poll_settle.py` | pre-merge |
| O3 the chip shows the note only while the stage runs | `apps/frontend-web/src/cardStop.test.tsx` | pre-merge |

## Steps

1. `card_intake.py`: a new `_note_question` for the code stage, called from `apply_polled` → verify by `pytest tests/test_card_poll_settle.py tests/test_chain_replay.py tests/test_card_lifecycle_model.py`
   Deps: none
   Traps: the card model gate: run `factory verify run model-cfactory-card-lifecycle` after the code commit.
   Skills: none
2. `CardParts.tsx`: show `waits_for` of a running stage → verify by `npx vitest run src/cardStop.test.tsx`
   Deps: 1
   Traps: none
   Skills: none

## Tests

The commands of the steps, then the whole suite in CI.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: `pytest tests/test_card_*.py tests/test_chain_replay.py tests/test_tfactory_outcome.py` → all passed
- 1 red: `the new test against the old code` → 1 failed, no note on the code stage
- 2: `npx vitest run src/cardStop.test.tsx` → 45 passed
- O1: tests/test_card_poll_settle.py
- O2: tests/test_card_poll_settle.py
- O3: apps/frontend-web/src/cardStop.test.tsx

## Review triage

- codex-plan r1: 4 findings
- codex-plan r1 F1 [blocker] a warning in the detail hides the note => fixed (apps/backend/cfactory/card_intake.py)
- codex-plan r1 F2 [blocker] a row without an update time never shows the note => rejected: AIFactory writes the time with the pause (seen on the real paused task), and results already need it
- codex-plan r1 F3 a reason that outlives the pause keeps the note => fixed (apps/backend/cfactory/card_intake.py)
- codex-plan r1 F4 a failed note write skips the result of that poll => rejected: both writes go to the same row, and the next poll repeats them
- codex-diff r1: 1 finding
- codex-diff r1 F1 a row from before the attempt clears the note => fixed (apps/backend/cfactory/card_intake.py)

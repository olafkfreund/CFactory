---
status: draft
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
- **O3.** The board shows the note on the code chip. Other details of a running code stage stay in the tooltip.

## Design

`_note_waiting` already does this for the plan stage on each poll. It takes the stage as an argument, and for
the code stage it uses `item.review_reason == "needs_input"`, which AIFactory keeps until the answer. A row from
before this attempt was sent is not used (`_fresh`). It still replaces only its own notes.

Rejected: reading the question's text onto the card. The work item already shows it.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the code stage says what it waits for | `tests/test_card_poll_settle.py` | pre-merge |
| O2 the note goes away and changes nothing else | `tests/test_card_poll_settle.py` | pre-merge |
| O3 the chip shows only a waiting note | `apps/frontend-web/src/cardStop.test.tsx` | pre-merge |

## Steps

1. `card_intake.py`: `_note_waiting` for the plan and code stages, called from `apply_polled` → verify by `pytest tests/test_card_poll_settle.py tests/test_chain_replay.py tests/test_card_lifecycle_model.py`
   Deps: none
   Traps: a stage that is `stopping` keeps the detail of its stop. The card model gate: run `factory verify run model-cfactory-card-lifecycle` after the code commit.
   Skills: none
2. `CardParts.tsx`: show the detail of a running code stage when it starts with "waits for you:" → verify by `npx vitest run src/cardStop.test.tsx`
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

## Review triage

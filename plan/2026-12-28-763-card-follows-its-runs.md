---
status: approved
issue: 763
spec: spec/2026-12-28-763-card-follows-its-runs.md
tiers:
  1: "standard — a test that replays recorded messages"
  2: "heavy — tenant and project boundaries of a card lookup"
  3: "heavy — money: one paid verification for one build"
  4: "heavy — money: the poll may now send the next stage"
reviewers:
  - codex (diff)   # a provider other than the implementer
files:
  - intent/2026-12-28-763-card-follows-its-runs.md
  - spec/2026-12-28-763-card-follows-its-runs.md
  - plan/2026-12-28-763-card-follows-its-runs.md
  - apps/backend/cfactory/adapters/aifactory.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/cards.py
  - tests/test_chain_replay.py
  - docs/guides/planning-board.md
dependencies: []
---

# Plan: a card follows the runs of its stages to the end

An event finds its card by the task id the stage recorded. The test stage takes over the
TFactory run AIFactory starts. The poll takes `awaiting_merge` as a completed build. The
manager does all steps in order; PR to `dev`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a finished build settles the code stage under any key | `test_the_whole_chain_finishes_the_card` | pre-merge |
| O2 one build, one paid verification | same test: the list of calls sent | pre-merge |
| O3 the verdict ends the card, with the reason | `test_a_failed_verdict_blocks_the_card_and_says_why` | pre-merge |
| O4 polling alone reaches the same end | `test_polling_alone_finishes_the_card` | pre-merge |
| O5 another run never moves the card | `test_the_same_spec_id_of_another_build_is_not_this_test` and the existing card tests | pre-merge |
| O6 the chain is replayed on every pull request | `tests/test_chain_replay.py` in the normal test job | pre-merge |

## Steps

1. `tests/test_chain_replay.py`: replay plan, build, pull request and verdict → red on the old code
   Deps: none
   Traps: PFactory answers `session_id`, AIFactory `<project>:<spec>`, TFactory the bare spec id
   Skills: none
2. `cards.py` `list_by_stage_run`; `card_intake.py` `_run_holders`, `_settle_by_session` for any stage → verify by step 1's code stage and `test_card_pfactory_event.py`
   Deps: 1
   Traps: soft-deleted cards still claim ids; the unscoped store of the relay socket (#704)
   Skills: none
3. `card_intake.py` `_send` keeps `hands_over`; `_advance` adopts instead of sending → verify by the list of calls in step 1's test
   Deps: 2
   Traps: a person's Test press must win over the adoption; `dispatched_at` is the build's
   Skills: none
4. `adapters/aifactory.py` `awaiting_merge`; `apply_polled` for an adopted test, with the note after 15 minutes → verify by the polling test
   Deps: 3
   Traps: `_claims` must still refuse two owners
   Skills: none

## Post-merge

1. Release AIFactory with the `tfactory_handoff` answer first, then CFactory.
2. Look at FCT-185 by hand before the CFactory release: its build has no `hands_over`.

## Tests

`pytest tests`, all green; the gates of `code-quality.yml` on the changed files.

## Rollback

Revert the pull request. The new fields on stage records are ignored by the old code.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_chain_replay.py` → 6 failed: done, dispatched, queued, as on the live card

## Review triage

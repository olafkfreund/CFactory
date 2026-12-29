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

- Steps 3 and 4: the adoption sits in `dispatch_stage`, not in `_advance`, so a press of Run
  or Test after the build follows AIFactory's run too. Only a build that already had a test
  attempt gets a run of its own (review r1 F1).
- Step 2: two holders that both sit on the event's key are still told apart by the existing
  key rules, not refused, because the existing card tests rely on it.
- `tests/test_card_pfactory_event.py` changes in two lines: the store method was renamed.
- `upstream_ws.py` changes: the live feed dropped a verdict's outcome (review r3 F2).
- `verify/ledger.tsv` and `verify/history.tsv` change: the card model covers these files.
- TFactory #2019 was found on the way and is released before this too: its list said
  `success` for a run that needs a person.

## Evidence

- 1 red: `pytest tests/test_chain_replay.py` → 6 failed: done, dispatched, queued, as on the live card

- 2 red: `pytest tests/test_chain_replay.py` → 6 failed: code stays dispatched
- 3 red: `pytest tests/test_chain_replay.py` → 6 failed: test stays queued
- 4 red: `pytest tests/test_chain_replay.py` → test_polling_alone_finishes_the_card failed
- 1: `pytest tests/test_chain_replay.py` → 23 passed
- 2: `pytest tests/test_chain_replay.py tests/test_card_pfactory_event.py` → passed
- 3: `pytest tests/test_chain_replay.py -k press` → 2 passed
- 4: `pytest tests/test_chain_replay.py -k "polling or late or never_came"` → 3 passed
- O1: tests/test_chain_replay.py
- O2: tests/test_chain_replay.py
- O3: tests/test_chain_replay.py
- O4: tests/test_chain_replay.py
- O5: tests/test_chain_replay.py
- O6: tests/test_chain_replay.py

## Review triage

- codex-diff r1: 10 findings
- codex-diff r1 F1 [blocker] a press of Run or Test could send a second paid run => fixed (tests/test_chain_replay.py)
- codex-diff r1 F2 [blocker] two cards could get the same stop target from the poll => fixed (tests/test_chain_replay.py)
- codex-diff r1 F3 [blocker] a key match broke a tie between holders => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F4 [blocker] a foreign verdict on the card's own key was taken => fixed (tests/test_chain_replay.py)
- codex-diff r1 F5 [blocker] the attempt could change between lookup and settling => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F6 [blocker] a failed verdict was overwritten by a later build report => fixed (tests/test_chain_replay.py)
- codex-diff r1 F7 a row with another id could name the project => fixed (tests/test_chain_replay.py)
- codex-diff r1 F8 the missing-run notice stayed after the run was found => fixed (tests/test_chain_replay.py)
- codex-diff r1 F9 the polling test used a time after the adoption => fixed (tests/test_chain_replay.py)
- codex-diff r1 F10 an existing test changed outside the listed files => fixed (plan/2026-12-28-763-card-follows-its-runs.md)
- codex-diff r2: 5 findings
- codex-diff r2 F1 [blocker] an older success on the card's key hid a late failure => fixed (tests/test_chain_replay.py)
- codex-diff r2 F2 [blocker] the build's key counted as a test's id => fixed (tests/test_chain_replay.py)
- codex-diff r2 F3 [blocker] a late report from before a re-run could settle it => fixed (tests/test_chain_replay.py)
- codex-diff r2 F4 [blocker] an old listing could name the project of the current run => fixed (tests/test_chain_replay.py)
- codex-diff r2 F5 a queued test stopped meanwhile was started again => fixed (tests/test_chain_replay.py)
- codex-diff r3: 4 findings
- codex-diff r3 F1 [blocker] an old verdict on the card's own key could finish the test => fixed (tests/test_chain_replay.py)
- codex-diff r3 F2 [blocker] the live feed dropped the outcome, so a failure read as a pass => fixed (apps/backend/cfactory/upstream_ws.py)
- codex-diff r3 F3 [blocker] a late failure was lost for a test the card sent itself => fixed (tests/test_chain_replay.py)
- codex-diff r3 F4 an event without a time counts as new => rejected: every TFactory completion event carries `time` (`cloudevents_fields`)

---
status: approved
issue: olafkfreund/CFactory#788
tiers:
  1: "standard, two texts that depend on what is queued, each with a test"
files:
  - apps/backend/cfactory/card_intake.py
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/cards.test.tsx
  - tests/test_card_stage_actions.py
  - verify/history.tsv   # the recorded run of the card model
  - verify/ledger.tsv
  - plan/2027-01-02-788-run-after-plan-only.md
dependencies: []
reviewers:
  - codex   # diff review, default of agent-team mode
---

# Run during a plan that was started alone says what to do

## Why
*Plan only* queues no build and no test. *Run* during that plan is refused with "the sequence is already in motion". That
is not true, and the card stops after its plan.

## Proposed outcome
- **O1.** When a stage after the running one is not queued, the refusal and the button's hint name it.
- **O2.** The refusal no longer claims that the sequence is in motion; it says to press *Run* again when the stage has ended.

## Design
Only the two texts change: the message of `stage_already_running` and `stageBlocker` in the front end. *Run* after the
plan already continues with the build, and a test covers that.

Rejected: queueing the later stages during the run. It was built and reviewed on 2027-01-02. The review found five ways to
send a stage twice or never (two stages at once, a stage that ends, fails or is stopped meanwhile, an earlier failed stage).
That is too much risk for one saved click.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 true text | one new test in each of the two test files | pre-merge |
| O2 no false claim | the same test in the backend | pre-merge |

## Steps
1. Tests (red), then the two texts, then the recorded model run. Check: `tests/test_card_stage_actions.py`,
   `cards.test.tsx`, both suites.
   Deps: none

## Tests
Both suites.

## Rollback
Revert the commit.

## Deviations

## Evidence

- 1 red: `pytest tests/test_card_stage_actions.py -k nothing_follows` → 1 failed, the old text
- 1: `pytest tests/test_card_stage_actions.py` → 112 passed
- O1: `vitest run` → passed, the new test among them
- O2: `factory verify run model-cfactory-card-lifecycle` → holds

## Review triage

- codex-diff r1: 3 findings
- codex-diff r1 F1 "on its own" is false when two stages run => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F2 the advice ignored a stage that is being stopped => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F3 "in motion" is false after an earlier failed stage => fixed (apps/backend/cfactory/card_intake.py)

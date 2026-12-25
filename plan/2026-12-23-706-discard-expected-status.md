---
status: approved
issue: 706
spec: spec/2026-12-23-706-discard-expected-status.md
tiers:
  1: "heavy - concurrency: closes a race between an approval and a discard"
  2: "light - one guide section"
  3: "light - reruns the recorded model, no code"
reviewers:
  - agy (plan)   # second provider checks the answer table against PFactory
  - agy (diff)   # independent check of the confirmed-stop path on a 409
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_ops.py       # docstring
  - apps/backend/cfactory/routes_cards.py   # docstring
  - apps/backend/cfactory/mcp.py            # tool description
  - docs/guides/planning-board.md
  - tests/cards_harness.py
  - tests/test_card_stage_discard_status.py
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-23-706-discard-expected-status.md
  - spec/2026-12-23-706-discard-expected-status.md
  - plan/2026-12-23-706-discard-expected-status.md
dependencies: []
---

# Plan: stop a plan only in the status that was read

CFactory, branch `fix/706-discard-expected-status` off `dev`. The PR says
`Closes #706` and that PFactory#1271 must be released first.

A plan stop reads the PFactory session, then discards it. PFactory discards from
any status, so a plan approved in between is discarded. PFactory `dev`
(44932260, PFactory#1271 as PR #1272) takes `expected_status` on
`POST /api/plan/sessions/{sid}/discard`:

- another status: 409, `detail` is `{code: "status_mismatch", message, status,
  expected_status}`;
- a session held by a run or an emit: 409, `detail` is a string;
- already `discarded`: 200;
- a PFactory without #1271 forbids unknown fields: 422, `detail` is a list with
  `{type: "extra_forbidden", loc: ["body", "expected_status"], ...}`.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Done when

- A plan approved or emitted after the read is not discarded (O1); one discarded
  in between counts as stopped (O2); another new status is not stopped and can be
  stopped again (O3); an older PFactory discards nothing and the person is told to
  update it (O4). The new tests show each.
- `detail` of each answer is as in the table of step 1.
- The whole of `tests/` passes, except
  `test_run_refuses_cfactory_from_outside_the_snapshot`, which fails on `dev` in
  a fresh copy on this machine too.

## Steps

1. Send the status and read the answer. Tests first, in
   `tests/test_card_stage_discard_status.py`.
   - `apps/backend/cfactory/card_intake.py`, at `_PLAN_ACCEPTED` (about line
     1578): add `_PLAN_KEPT = "the plan is already {}; PFactory keeps it"`, used
     by the read-state refusal and the mismatch one.
   - Add `_discard_refused(relay, found)` for every answer that is not 2xx. It
     keeps `_discard_plan` under ruff's return limit.

     | Answer | Return | `detail` |
     | ------ | ------ | -------- |
     | 409 `status_mismatch`, `approved` or `emitted` | `upstream_refused` | `_PLAN_KEPT` |
     | 409 `status_mismatch`, `discarded` | stopped, `(True, None, relay)` | none |
     | 409 `status_mismatch`, other | `upstream_refused` | `the plan is now <status>, not <found>; nothing was discarded, stop again` |
     | 409 other | `upstream_refused` | unchanged relay |
     | 422 `extra_forbidden` at `["body","expected_status"]` | `upstream_refused` | `this PFactory is too old to discard a plan only in the status just read, so nothing was discarded; update PFactory, then stop again` |
     | else | `upstream_unconfirmed` | unchanged relay |

     A rewritten `detail` replaces the relay's `body` only.
   - In `_discard_plan`: the POST payload gains `"expected_status": found`. Remove
     the `shortcut:` comment. Never send the discard without the field.
   - Say in the `stop_stage` docstring, `routes_cards.py` (about line 571),
     `card_ops.py` (about line 1053) and `mcp.py` (about line 521) that
     `upstream_refused` is no longer only a 409.
   - `tests/cards_harness.py`: the fake discard answers the session with status
     `discarded`, as PFactory does.
   - Traps: a confirmed stop on a 409 is audited `ok` with status 409 (#643), and
     a test asserts it. A plan run is still never marked.
   - Check: `pytest tests/test_card_stage_discard_status.py
     tests/test_card_stage_rerun.py tests/test_card_stage_no_id.py`, and
     `python scripts/ratchet_lint.py --base origin/dev --package
     apps/backend/cfactory --package scripts`, also with `--tool mypy`;
     `ruff check` and `ruff format --check --config ruff.toml
     apps/backend/cfactory scripts`.
2. `docs/guides/planning-board.md`, "Stopping a plan": replace the sentences that
   say a session approved in between is discarded with the two new bullets. The
   repo has no changelog, and `openapi.yaml` does not describe the stage stop.
   - Check: read the section.
3. `card_intake.py` is covered by `model-cfactory-card-lifecycle`, so CI calls
   the recorded evidence stale. Commit steps 1 and 2, then rerun with
   `factory verify` (guide, "Updating the evidence"); never edit `verify/` by
   hand. The model does not change. `plan` transitions touched: `stopping` to
   `stopped` (mismatch `discarded`), `stopping` to `dispatched` (the new
   refusals).
   - Check: `pytest tests/test_card_lifecycle_model.py`.

## Tests

All of `tests/` in four parts, each with a temporary `HOME`.

## Rollback

Revert the merge commit. No data changes. A PFactory with #1271 still takes a
discard without the field.

## Deviations

## Evidence

- 1 red: `pytest tests/test_card_stage_discard_status.py` with the code of dev → 6 failed, 2 passed
- 1: 7143870
- 1: `pytest` over the whole of tests/ in four parts, before step 3 → 2620 passed, 1 skipped, 4 failed (three stale gates that step 3 clears; test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev on this machine too)
- 1: `python scripts/ratchet_lint.py --base origin/dev`, for ruff and mypy → no new violations
- 2: docs/guides/planning-board.md
- 3: db4566d
- 3: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_stage_discard_status.py` → 8 passed
- O2: `pytest tests/test_card_stage_discard_status.py` → 8 passed
- O3: `pytest tests/test_card_stage_discard_status.py` → 8 passed
- O4: `pytest tests/test_card_stage_discard_status.py` → 8 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 a mismatch answer without a status gives an odd sentence => rejected: PFactory always sends the status with this code, and the plan is kept either way
- agy-plan r1 F2 the check of step 1 omits the type check => fixed (7e06ccd)
- agy-plan r1 F3 the intent speaks of tests that do not exist yet => fixed (7e06ccd)
- agy-diff r1: 0 findings

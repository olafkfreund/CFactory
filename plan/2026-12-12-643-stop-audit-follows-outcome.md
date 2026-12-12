---
status: approved
issue: 643
spec: spec/2026-12-12-643-stop-audit-follows-outcome.md
tiers:
  1: "light — one-line change in one file plus two tests, with an existing check"
files:
  - apps/backend/cfactory/card_ops.py
  - tests/test_card_stage_actions.py
  - plan/2026-12-12-643-stop-audit-follows-outcome.md
dependencies: []
reviewers:
  - "claude (diff): default diff review; no plan review, the only step is light and has a check"
---

# Plan: a stop confirmed by "not running" is not audited as failed

CFactory, branch `fix/643-stop-audit-follows-outcome` off `dev`. The PR says `Closes #643`.

## Decisions carried from the spec

- In `stop_card_stage` (`apps/backend/cfactory/card_ops.py`, about line 919), change `ok=bool(relay and relay.get("ok")),` to `ok=bool(relay and relay.get("ok")) or result["outcome"] == "stopped",`. Nothing else in the function changes.
- The status code stays the upstream's literal answer, so a confirmed "not running" entry reads `(404, True)`.
- `ok` says whether the stop took effect: an attempt settled by a completion event while the relay was out is also `ok=True`, with the relay's own status code.
- No schema change, no new audit field; the caller's answer (`outcome`, `reason`) does not change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A stop whose outcome is stopped is audited ok=True and keeps the upstream status code | new test test_a_stop_confirmed_by_not_running_is_audited_as_succeeded in tests/test_card_stage_actions.py, red before the change | pre-merge |
| O2 A stop the upstream does not confirm is audited ok=False | new test test_an_unconfirmed_stop_is_audited_as_failed and the existing test_an_unsent_stop_is_not_audited_as_succeeded in tests/test_card_stage_actions.py | pre-merge |

## Steps

1. `tests/test_card_stage_actions.py`: after `test_not_running_does_not_confirm_a_test_stop`, add two tests with the module's `_coded`, `stop` and `upstream` helpers:
   - `test_a_stop_confirmed_by_not_running_is_audited_as_succeeded`: `upstream.overrides[STOP_PATH] = (404, {"detail": "Task is not running"})`, stop the code stage, assert the outcome is `stopped`, the single `stop_card_stage` audit entry is `(status_code, ok) == (404, True)` and `audit.verify() == []`;
   - `test_an_unconfirmed_stop_is_audited_as_failed`: `upstream.fail_at(STOP_PATH)`, stop the code stage, assert the outcome is `stop_accepted` and the entry's `ok` is False with the upstream's failing status code.

   Run them and record the failure of the first, then make the one-line change in `apps/backend/cfactory/card_ops.py`.

   → verify by:
   ```bash
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_card_stage_actions.py
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
   - New test functions need `-> None` and typed arguments.
   - The second test passes before the change; only the first is the red test.
   - Commit with `--no-verify`: the shared venv fails unrelated pre-commit hooks; CI runs the same gates.

## Post-merge

None.

## Tests

The step's two commands. Expected: every test in `tests/test_card_stage_actions.py` passes and the ratchet says PASSED.

## Rollback

Revert the commit.

## Deviations

- The PR body carries no `check_plan_evidence.py --pr-body` block: CFactory has no such script. The body follows the shape of the other CFactory PRs.
- The changed line carries a one-line comment naming #643.

## Evidence

- 1 red: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py -k "audited_as_succeeded or audited_as_failed"` on the unchanged card_ops.py → 1 failed, 2 passed, `assert (404, False) == (404, True)`
- 1: b1cfbc9
- 1: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py` → 67 passed
- 1: `python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts` → ratchet PASSED: no changed file regressed; new violations: none.
- 1: `ruff format apps/backend/cfactory/card_ops.py tests/test_card_stage_actions.py` → 2 files left unchanged
- O1: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py` → 67 passed, including test_a_stop_confirmed_by_not_running_is_audited_as_succeeded
- O2: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py` → 67 passed, including test_an_unconfirmed_stop_is_audited_as_failed and test_an_unsent_stop_is_not_audited_as_succeeded

## Review triage
- claude-diff r1: 3 findings
- claude-diff r1 F1 files: omits the intent and spec files => rejected: workflow artifacts outside files:
- claude-diff r1 F2 ok=True is also recorded when a STOPPING attempt finishes on its own => rejected: by design, ok says whether the stop took effect, and it is always the same run
- claude-diff r1 F3 the second test asserts status_code >= 500 and not the exact reason => rejected: it guards against widening ok, which it does

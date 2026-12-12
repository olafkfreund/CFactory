---
status: approved
issue: 640
spec: spec/2026-12-12-640-stop-audit-unsent.md
tiers:
  1: "light — one-line change in one file plus one test, with an existing check"
files:
  - apps/backend/cfactory/card_ops.py
  - tests/test_card_stage_actions.py
  - plan/2026-12-12-640-stop-audit-unsent.md
dependencies: []
---

# Plan: a stop that sends nothing upstream is not audited as succeeded

CFactory, branch `fix/640-stop-audit-unsent` off `dev`. The PR says `Closes #640`.

## Decisions carried from the spec

- In `stop_card_stage` (`apps/backend/cfactory/card_ops.py:919`), change `ok=bool(relay is None or relay.get("ok")),` to `ok=bool(relay and relay.get("ok")),`. Nothing else in the function changes; the status code for an unsent relay is already 0.
- `relay` is `None` when `stop_stage` sent nothing upstream: a plan stage (`upstream_stop_unsupported`), an attempt with no upstream id (`no_upstream_id`), or a reservation too old to send (`upstream_unconfirmed`). The line runs only for a pending entry, so a stage stopped before dispatch (audited `ok=True` at reservation) is unaffected.
- No schema change, no new audit field, and `finish_stop` is still called so the entry does not stay pending.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A stop that sends no upstream request and leaves the stage not stopped is audited ok=False with status 0 | new test test_an_unsent_stop_is_not_audited_as_succeeded in tests/test_card_stage_actions.py, red before the change | pre-merge |
| O2 A confirmed stop and a stop before dispatch are audited as today | tests/test_card_stage_actions.py passes unchanged apart from the new test | pre-merge |

## Steps

1. `tests/test_card_stage_actions.py`: add `test_an_unsent_stop_is_not_audited_as_succeeded(client, cards, audit, upstream)` after `test_stopping_a_running_plan_holds_the_rest_of_the_sequence` (about line 774), using the module's `_card`, `act`, `stop` and `_entry` helpers:
   - create a `hard` card, `act(client, key, "run")`, then stop the plan stage with `stop(client, key, _entry(cards, key, "plan"), "plan")`;
   - assert the answer is `("stop_accepted", "upstream_stop_unsupported")`, `upstream.paths == [PLAN_DOOR]` and the plan entry's status is `stopping`;
   - assert the single `stop_card_stage` audit entry has `(status_code, ok) == (0, False)` and `audit.verify() == []`.

   Run it and record the failure, then make the one-line change in `apps/backend/cfactory/card_ops.py:919`.

   → verify by:
   ```bash
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_card_stage_actions.py
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
   - New test functions need `-> None` and typed arguments (mypy strict in the ratchet).
   - Commit with `--no-verify`: the shared venv fails unrelated pre-commit hooks; CI runs the same gates.

## Post-merge

None.

## Tests

The step's two commands. Expected: every test in `tests/test_card_stage_actions.py` passes and the ratchet says PASSED.

## Rollback

Revert the commit.

## Deviations

- The PR body carries no `check_plan_evidence.py --pr-body` block: neither CFactory nor the hub's `main` has that script. The body follows the shape of the other CFactory PRs.
- The ratchet gates `apps/backend` and `scripts` only, so the new test is not typed-checked by it. `ruff check` on the test file reports the same 5 findings as `dev` (4 unused fixture arguments and the import block), none from this change.

## Evidence

- 1 red: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py -k test_an_unsent_stop_is_not_audited_as_succeeded` on the unchanged card_ops.py → 1 failed, `assert (0, True) == (0, False)`
- 1: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py` → 65 passed
- 1: `ruff format --check apps/backend/cfactory/card_ops.py tests/test_card_stage_actions.py` → 2 files already formatted
- O1: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py` → 65 passed, including test_an_unsent_stop_is_not_audited_as_succeeded
- O2: `PYTHONPATH=apps/backend pytest -q tests/test_card_stage_actions.py` → 65 passed, including test_stop_audit_is_committed_with_the_reservation_and_completed_in_place

## Review triage
- claude-diff r1: 3 findings
- claude-diff r1 F1 a 404 from a not-running service yields outcome stopped while the audit records ok=False status 404 (pre-existing) => rejected: the audit records the upstream's literal answer, and the stopped outcome is derived from it on purpose
- claude-diff r1 F2 only the upstream_stop_unsupported path is tested => rejected: the other two paths reach the same expression with relay None
- claude-diff r1 F3 files: omits the intent and spec files in the diff => rejected: workflow artifacts outside files:

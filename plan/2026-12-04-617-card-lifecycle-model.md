---
status: draft
issue: 617
spec: spec/2026-12-04-617-card-lifecycle-model.md
tiers:
  1: "heavy — verifies installed code and confines source imports to the model snapshot"
  2: "standard — implements the finite card adapter and checks production decisions"
  3: "heavy — binds the exhaustive result and planted control to committed evidence"
  4: "heavy — makes the data-only ledger check a required backend CI step"
reviewers:
  - claude (plan) # Check fidelity to production decisions, engine identity and the CI boundary.
  - claude (diff) # Confirm the code, red control and evidence follow the approved plan.
files:
  - plan/2026-12-04-617-card-lifecycle-model.md
  - scripts/model_check_cfactory_card.py
  - scripts/models/cfactory-card-lifecycle.json
  - scripts/models/requirements-model-check.txt
  - tests/requirements-test.txt
  - tests/test_card_lifecycle_model.py
  - verify/ledger.tsv
  - verify/history.tsv
  - verify/red/model-cfactory-card-lifecycle.txt
  - .github/workflows/test.yml
  - docs/guides/planning-board.md
dependencies:
  - scripts/models/requirements-model-check.txt
  - tests/requirements-test.txt
  - .github/workflows/test.yml
---

# Plan for bounded checking of CFactory card decisions

Use the Factory checker already merged at
`c18105585ecaf0064d3632082cf9fbb6ea41aa0a`. The model exercises CFactory's
existing stage admission and board status helpers. Dispatch and terminal events
are modeled inputs. The runner has no live services, database, retries or
deployment duties.

## Steps

1. In `scripts/models/requirements-model-check.txt`, pin `factory-cli` from the public Factory Git repository at the full revision above and subdirectory `shared/factory-cli`. Include it as a test-only requirement from `tests/requirements-test.txt`. In `scripts/models/cfactory-card-lifecycle.json`, commit version 1, the registered model ID, engine commit and SHA-256 values `176db8e4cdfe2a0a3494841be11bffc415fd7506cb4c76372ad53d05564fd505` for `model_checker.py` and `34cd829a0622050dfeb46942d11774a4e2799aee88d2f67199586733e73a9691` for `model_report.py`. In the fixed runner at `scripts/model_check_cfactory_card.py`, resolve repository paths from its own file. Check that the installed `factory-cli` distribution's PEP 610 record denotes the expected Factory Git URL, full commit and package subdirectory, and hash the two resolved installed files before importing them. After import, reject if either module does not resolve to the checked file. Provide a fixed `--check-engine` mode that reports the match without building or exploring a model. For a normal run, prepend only snapshot `apps/backend` for production imports, then verify `cfactory.card_intake`, `cards`, `models`, `status_taxonomy` and `cfactory._contracts.factory_contracts` resolve under the expected snapshot package. Refuse any mismatch and record the verified engine commit, interpreter, and installed `pydantic`, `pydantic-settings`, `httpx` and `sqlalchemy` versions in the structured report. Install the pin with the existing backend/test requirements in a disposable test virtualenv. Test mismatched commit, hashes, distribution origin and module locations in `tests/test_card_lifecycle_model.py`; record one failing regression before implementation.
   Deps: none.
   Traps: The model checker runs as `python3 -I` from the ledger snapshot. Use the test virtualenv's original `bin` directory on PATH so its child interpreter sees the pinned package. No production dependency or runtime requirements change.

2. In the runner, construct immutable states from three production stage slots (`PLAN`, `CODE`, `TEST`), with each record absent, queued, dispatched, done or failed and each upstream slice absent, running, completed, failed or stuck. Build real `Card` and `WorkItem` objects with fixed identifiers and timestamps. Use a finite set of named starts covering a full sequence across presence/absence of tier, project and correlation; a build-only card; a completed plan without a build verdict; and the independent test-prerequisite probes of completed build without correlation and correlation without completed build. Keep optional plan/code/test state absent where the chosen case has no such stage. Do not generate the Cartesian product of arbitrary stage records. Probe every stage from each discovered state against `card_intake.py:408` `refuse_reason`. Check independently the ordered expected codes `no_tier`, `stage_already_running`, `no_build_to_verify` and `no_intake_project`, or admission; a probe does not change the state. Use the helper's actual refusal to construct the shared engine's accepted/refused transition and surface mismatched refusal codes. Model dispatch of the next eligible queued stage, with write-once correlation, and inject running or terminal input only for a dispatched stage. Success settles its record and makes later work eligible. Failure or stuck settles it as failed and disallows new dispatches. Wait is an explicit self-loop. At each state compare the independent expected pending set and visible projection with `pending_stages` and `card_status_for` at lines 478 and 824. Check visibility precedence test → code → plan, with no slice returning no projection. Running or completed plan remains in progress, the selected failed/stuck slice projects blocked, and completed code or test projects done only with no pending stages. For each stage, add a progress obligation from dispatched to done or failed. Give that stage's success, failure and stuck transitions one fairness group. Running and wait do not take the group and keep its terminal actions enabled. Do not add an eventual-dispatch obligation. In tests, exercise named initial cases, transitions, priority/precedence and group membership directly; full exploration runs locally through the pinned shared engine. Capture the failing helper/projection test before implementing it.
   Deps: 1.
   Traps: `refuse_reason` checks the running state for the requested stage only. The model's sequence dispatch guard is separate from its read-only admission probe. Model failure/stuck terminal events separately from the environmental write-back code.

3. Add the exhaustive `model-cfactory-card-lifecycle` rule in `verify/ledger.tsv` with exactly `["python3","-I","scripts/model_check_cfactory_card.py"]`. Cover the descriptor, runner, pinned requirement, `apps/backend/cfactory/card_intake.py`, `cards.py`, `models.py`, `status_taxonomy.py` and `_contracts/factory_contracts/`. In a disposable copy, bypass the production missing-build guard for test admission and run the model; capture the actual shortest failing probe and the v1 report as compatible red evidence in `verify/red/model-cfactory-card-lifecycle.txt`. The planted source modification never enters the task branch. Commit the rule and red evidence before running `factory verify run model-cfactory-card-lifecycle --note 'Checked the committed card model and replayed the planted admission defect'` from the test virtualenv. Commit the generated ledger and history separately. Run the local CLI and bound MCP with their defaults, then a deliberately small state limit; the default completes and the small limit reports bounded and progress undecided. Verify wrong engine identity or an imported CFactory helper outside the snapshot fails. Confirm the committed ledger reports holds. Document the trusted local command, scope, progress assumptions and evidence procedure under `docs/guides/planning-board.md`.
   Deps: 2.
   Traps: A code-only copy of the cap or a missing proof cannot count as holds. Preserve existing ledger compatibility and append-only history. Capture the registered model's failing entry-point or seeded control before recording green.

4. Extend Backend pytest in `.github/workflows/test.yml:33-47` to fetch full history, verify the pinned engine without exploring, and validate recorded ledger data. For a PR pass the event's exact base and head SHAs as environment values and verify both resolve to local commit objects; do not validate the synthetic PR merge commit as head. For a push with an available nonzero predecessor, use that commit and the pushed head. For reusable or fresh-ref invocations without a usable comparison, inspect the exact checked-out commit's evidence and require this model's row to be present and holds; do not pass equal SHAs to the diff gate as a substitute for checking current status. Use the pinned `python3 -P -m factory_cli.verification check --root . --base-sha … --head-sha …` for a valid comparison; use the pinned status path and require the expected row on the explicit no-comparison route. Keep `contents: read`, existing backend tests and frontend gates. Check the execution path locally with a disposable Git commit touching covered source, which must raise stale evidence using only Git objects. Verify the fallback with current and stale working snapshots and show that no hosted evidence step runs the registered model. Run backend pytest and the full required dev PR CI before merging the CFactory companion. Record the parent Factory issue after the CFactory PR merges.
   Deps: 3.
   Traps: Verify the check runs inside the existing required backend job. Never interpolate PR refs as shell code, silently accept an unresolved real PR head/base, or execute a command from a ledger row in the hosted evidence step. Capture a failing stale-proof check before final CI verification.

## Tests

- Run `PYTHONPATH=apps/backend pytest -q tests/test_card_lifecycle_model.py tests/test_card_intake.py`, followed by the existing backend suite.
- Replay the seeded dispatch bypass and use `factory verify model-check scripts/models/cfactory-card-lifecycle.json` from an exact committed source snapshot. Confirm full exploration, lower-bound incompleteness, and CLI/MCP agreement.
- Run the pinned check-only ledger module on exact Git objects with fresh and stale evidence. Run the Factory artifact checker with `--root . --slug 2026-12-04-617-card-lifecycle-model`, lint/type checks and `git diff --check`. Require green Backend pytest, Frontend typecheck + build and branch protection before merge.

## Rollback

Withdraw the unmerged branch if the engine or CI proves incompatible. After
merge, keep ledger history append-only. A rollback affecting the covered
files must refresh evidence or use a reviewed rule migration if the model is
retired. The model introduces no CFactory production dependency.

## Deviations

None.

### Evidence

### Review triage

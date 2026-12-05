---
status: approved
approved_digest: fd577961dad3b760
spec_digest: f8b77f897f4466c0
issue: 617
spec: spec/2026-12-04-617-card-lifecycle-model.md
tiers:
  1: "heavy — verifies installed code and confines source imports to the model snapshot"
  2: "standard — implements the finite card adapter and checks production decisions"
  3: "heavy — binds the exhaustive result and planted control to committed evidence"
  4: "heavy — makes the data-only ledger check a required backend CI step"
coders:
  1: claude # Fable-only wave (owner, 2026-12-05): the team's Claude implementer takes every step
  2: claude # same reason; runs after step 1 in the same worktree
  3: claude # same reason; runs after step 2
  4: claude # same reason; runs after step 3
reviewers:
  - codex (plan) # Another provider than the Claude implementer checks fidelity to production decisions, engine identity and the CI boundary.
  - codex (diff) # Confirm the code, red control and evidence follow the approved plan.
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

1. In `scripts/models/requirements-model-check.txt`, pin `factory-cli` from the public Factory Git repository at the full revision above and subdirectory `shared/factory-cli`. Include it as a test-only requirement from `tests/requirements-test.txt`. In `scripts/models/cfactory-card-lifecycle.json`, commit version 1, the registered model ID, engine commit and SHA-256 values `176db8e4cdfe2a0a3494841be11bffc415fd7506cb4c76372ad53d05564fd505` for `model_checker.py` and `34cd829a0622050dfeb46942d11774a4e2799aee88d2f67199586733e73a9691` for `model_report.py`. In the fixed runner at `scripts/model_check_cfactory_card.py`, resolve repository paths from its own file. Check that the installed `factory-cli` distribution's PEP 610 record denotes the expected Factory Git URL, full commit and package subdirectory, and use `importlib.metadata.distribution('factory-cli').locate_file` to hash the two resolved installed files before importing any Factory modules. After import, reject if either module does not resolve to the checked file. Handle exact single-argument `--check-engine` before calling the shared runner parser or importing CFactory code. Report the pin match without building or exploring a model. For a normal run, prepend only snapshot `apps/backend` for production imports, then verify `cfactory.card_intake`, `cards`, `models`, `status_taxonomy` and `cfactory._contracts.factory_contracts` resolve under the expected snapshot package. Refuse any mismatch and record the verified engine commit, interpreter, and installed `pydantic`, `pydantic-settings`, `httpx` and `sqlalchemy` versions in the structured report. Install the pin with the existing backend/test requirements in a disposable Python 3.13 test virtualenv and repeat the dependency resolution and PEP 610 checks that passed in the planning preflight. Test mismatched commit, hashes, distribution origin and module locations in `tests/test_card_lifecycle_model.py`; record one failing regression before implementation.
   Deps: none.
   Traps: The model checker runs as `python3 -I` from the ledger snapshot. Use the test virtualenv's original `bin` directory on PATH so its child interpreter sees the pinned package. No production dependency or runtime requirements change.

2. In the runner, construct immutable states from three production stage slots (`PLAN`, `CODE`, `TEST`), with each record absent, queued, dispatched, done or failed and each upstream slice absent, running, completed, failed or stuck. Build real `Card` and `WorkItem` objects with fixed identifiers and timestamps. Use a finite set of named starts covering a full sequence across presence/absence of tier, project and correlation; a build-only card; a completed plan without a build verdict; and the independent test-prerequisite probes of completed build without correlation and correlation without completed build. Add probe-only starts where two refusals overlap, because no modeled transition removes a tier, project or correlation after dispatch: a dispatched stage on a card with no tier must report `no_tier`; a dispatched `TEST` with no completed build must report `stage_already_running`; and `TEST` with neither a completed build nor a project must report `no_build_to_verify`. These starts are ordinary model states: their dispatched stage keeps the same running, success, failure, stuck and wait transitions as any dispatched stage, so its progress obligation stays satisfiable (a dispatched start with only a wait loop fails the pinned checker's progress check, `model_checker.py:276` and `:354`). Keep optional plan/code/test state absent where the chosen case has no such stage. Do not generate the Cartesian product of arbitrary stage records. Probe every stage from each discovered state against `card_intake.py:408` `refuse_reason`. Check independently the ordered expected codes `no_tier`, `stage_already_running`, `no_build_to_verify` and `no_intake_project`, or admission; a probe does not change the state. Use the helper's actual refusal to construct the shared engine's accepted/refused transition and raise the shared `ModelError` with expected and observed codes when both sides refuse for different reasons. Mirror the dispatch structure at `card_intake.py:795-821`: dispatch can attempt only the first queued stage, and only when no stage is already dispatched or failed. Apply the real `refuse_reason` to that candidate. On refusal keep its record queued. On admission set it to dispatched and preserve a pre-existing correlation key or set a fixed modeled upstream reference, so every accepted dispatch leaves the card correlated. Inject running or terminal input only for a dispatched stage. Success settles its record and makes later work eligible. Failure or stuck settles it as failed and disallows new dispatches. Wait is an explicit self-loop. At each state compare the independent expected pending set and visible projection with `pending_stages` and `card_status_for` at lines 478 and 824. Construct the card from the state after the modeled event and pass `remaining=bool(pending_stages(card))` as in `apply_status`. The expected projection uses the independent pending set, so a production pending-set regression cannot hide behind the same incorrect input. Check visibility precedence test → code → plan, with no slice returning no projection. Running or completed plan remains in progress, the selected failed/stuck slice projects blocked, and completed code or test projects done only with no pending stages. For each stage, add a progress obligation from dispatched to done or failed. Give that stage's success, failure and stuck transitions one fairness group. Running and wait do not take the group and keep its terminal actions enabled. Do not add an eventual-dispatch obligation. Put the completion assumption in the structured report's metadata as one fixed sentence: each dispatched stage eventually receives a success, failure or stuck event (weak fairness per stage), and nothing is assumed about when a queued stage is dispatched. In tests, exercise named initial cases, the winning code of each overlapping refusal, transitions, priority/precedence and group membership directly; full exploration runs locally through the pinned shared engine. Capture the failing helper/projection test before implementing it.
   Deps: 1.
   Traps: `refuse_reason` checks the running state for the requested stage only. The model's sequence dispatch guard is separate from its read-only admission probe. Model failure/stuck terminal events separately from the environmental write-back code.

3. Create `verify/` and seed `verify/ledger.tsv` with the pinned validator's `ROW_FIELDS` header and one unchecked exhaustive `model-cfactory-card-lifecycle` row. Use `-` for unchecked run metadata and set the command to exactly `["python3","-I","scripts/model_check_cfactory_card.py"]`. Cover the descriptor, runner, pinned requirement, `apps/backend/cfactory/card_intake.py`, `cards.py`, `models.py`, `status_taxonomy.py` and `apps/backend/cfactory/_contracts/factory_contracts` with no trailing slash. In a disposable copy, bypass the production missing-build guard for test admission and run the model; capture the actual shortest failing probe and the v1 report as compatible red evidence in `verify/red/model-cfactory-card-lifecycle.txt`. Write a JSON object with the row `id`, the exact runner argv as `command`, the positive failing `exit`, the nonempty `defect` description and the serialized v1 report as the nonempty `output` string. The planted source modification never enters the task branch. Commit the rule and red evidence before running `factory verify run model-cfactory-card-lifecycle --note 'Checked the committed card model and replayed the planted admission defect'` from the test virtualenv. Commit the generated ledger and history separately. Run the local CLI and bound MCP with their defaults, then a deliberately small state limit; the default completes and the small limit reports bounded and progress undecided. Confirm the fairness sentence from step 2 appears in both the CLI and the MCP result of the complete run. Verify wrong engine identity or an imported CFactory helper outside the snapshot fails. Confirm the committed ledger reports holds. Document the trusted local command, scope, progress assumptions and evidence procedure, including that the model does not execute CFactory's actual `_settle` and persistence or retry paths, under `docs/guides/planning-board.md`.
   Deps: 2.
   Traps: A code-only copy of the cap or a missing proof cannot count as holds. Preserve existing ledger compatibility and append-only history. Capture the registered model's failing entry-point or seeded control before recording green.

4. Extend Backend pytest in `.github/workflows/test.yml:33-47` to fetch full history, verify the pinned engine without exploring, and validate recorded ledger data. For a PR pass the event's exact base and head SHAs as environment values and verify both resolve to local commit objects; do not validate the synthetic PR merge commit as head. For a push use the exact pushed head and its nonzero event predecessor if `git cat-file -e "$BEFORE^{commit}"` succeeds after fetching history. A predecessor is usable only if `git merge-base "$BEFORE" "$HEAD"` also succeeds, because the pinned `check_pr` (`verification.py:288-292`) fails without a common ancestor. When the predecessor is empty, zero, absent from the available history or unrelated to the head, use the no-comparison route. Apply the same rule to reusable calls with push event data. For reusable or fresh-ref invocations without a usable comparison, use the exact checked-out commit and confirm it equals the event head when one is supplied. Avoid the status CLI, which reads the working tree and exits zero for stale rows. For every route, use the pinned `Tree(root, revision)`, `ledger`, `history`, `model_definition` and `row_state` to require the registered model definition and a present row in `holds` at the exact head Git object. Do not pass equal SHAs to the diff gate as a substitute for checking current evidence. Use the pinned `python3 -P -m factory_cli.verification check --root . --base-sha … --head-sha …` when there is a valid comparison, in addition to the exact-head assertion. Run the engine identity check on all routes. The job checks out the PR merge commit, so bind the engine check to the same head as the ledger check: before it, require `git diff --quiet "$HEAD" -- scripts/model_check_cfactory_card.py scripts/models/cfactory-card-lifecycle.json scripts/models/requirements-model-check.txt` and fail with a request to update the branch when the working tree differs from the exact head. Also require the engine commit that `model_definition` returns from the head tree to equal the pinned commit that `--check-engine` verified. Keep `contents: read`, existing backend tests and frontend gates. Check the execution path locally with a disposable Git commit touching covered source, which must raise stale evidence using only Git objects. Check locally that a working tree whose pin differs from the head fails, and that a push whose predecessor shares no ancestor with the head takes the no-comparison route. Verify the fallback with current and stale committed trees, with dirty working files excluded from its inputs, and show that no hosted evidence step runs the registered model. Run backend pytest and the full required dev PR CI before merging the CFactory companion. Record the parent Factory issue after the CFactory PR merges.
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

## Draft review

Codex plan review, round 1 (2026-12-05, `codex exec --sandbox read-only`):
NOT READY with three confirmed findings, all fixed in this plan.

- F1 (blocker, confirmed): the engine check read the PR merge checkout while
  the ledger check read the exact head. Step 4 now binds both to the head.
- F2 (blocker, confirmed, `card_intake.py:408-431`): no modeled state had two
  refusals at once, so refusal order was unchecked. Step 2 adds probe-only
  starts for the overlaps.
- F3 (medium, confirmed, pinned `verification.py:288-292`): a push
  predecessor without a common ancestor would fail the comparison. Step 4
  sends it to the no-comparison route.

Codex confirmed the two module hashes, the dispatch guard, pending-stage and
projection claims, and that the pinned gate reads only Git objects. It did not
repeat the dependency-resolution preflight (unverified).

Round 2: NOT READY with two new confirmed findings, both fixed in this plan;
it confirmed the round 1 fixes are present. No third round was run (the wave
allows two), so these two fixes are not re-reviewed.

- F4 (blocker, confirmed, pinned `model_checker.py:276` and `:354`): a
  dispatched probe start with only a wait loop fails progress. Step 2 now
  keeps the terminal transitions for those starts.
- F5 (medium, confirmed): the green run did not state its completion
  assumption. Step 2 puts the fairness sentence in the report metadata and
  step 3 checks it in the CLI and MCP results.

## Deviations

- Slug: the artifacts keep `2026-12-04-617-card-lifecycle-model` although the
  wave of 2026-12-05 names slugs by its own date. The intent and spec were
  already approved under this slug, so they are reused, not rewritten.
- Branch: work continues on `feat/617-card-model-check`, created from
  `4e570b8` (the head of `feat/617-card-lifecycle-model`, which is checked out
  in another worktree).
- Implementer and reviewers: the draft named Codex as manager and implementer
  with Claude reviews (review triage F11). In the Fable-only wave of
  2026-12-05 Claude implements every step, and Codex reviews the plan and the
  diff. `coders:` and `reviewers:` were changed before approval.

### Evidence

- Planning preflight: `uv pip compile --python-version 3.13` resolved the CFactory backend/test requirements with the exact Factory VCS pin. A scratch install of the pinned package produced the expected PEP 610 origin, VCS revision and subdirectory, and both installed module hashes matched. The full Python 3.13 install and backend tests remain implementation checks.

### Review triage

- claude-plan r1: 11 findings
- claude-plan r1 F1 The model dispatch guard omitted conditions from production advance => fixed (step 2 specifies strict first-queued dispatch, refusal remaining queued, no dispatch during in-flight/failed work and correlation on acceptance)
- claude-plan r1 F2 Model projection omitted the actual remaining argument => fixed (step 2 passes pending stages from the post-event card and checks the pending set independently)
- claude-plan r1 F3 The proposed status path could accept unverified or working-tree evidence => fixed (step 4 reads and verifies the expected registered row and definition from exact commit objects on every route)
- claude-plan r1 F4 The red evidence contract was underspecified => fixed (step 3 names every required compatible JSON field)
- claude-plan r1 F5 Push comparison did not define a usable predecessor => fixed (step 4 confirms nonzero predecessor objects exist and uses the exact-head route otherwise)
- claude-plan r1 F6 A trailing slash in covered path text would be rejected => fixed (step 3 gives the normalized vendored taxonomy path)
- claude-plan r1 F7 The shared engine would not diagnose a changed refusal code without an explicit failure => fixed (step 2 uses ModelError for wrong refusal codes)
- claude-plan r1 F8 A module spec lookup could import code before verifying hashes => fixed (step 1 locates files through distribution metadata before importing)
- claude-plan r1 F9 The companion ledger does not yet exist => fixed (step 3 specifies the header, unchecked metadata and bootstrap)
- claude-plan r1 F10 The model does not run actual settle/write-back persistence => fixed (step 3 documents the model scope and sets the guide expectation)
- claude-plan r1 F11 Reviewer routing needed to match the implementing provider => fixed (Codex manager authors and implements these sequential steps; Claude reviews the plan and diff)
- codex-plan r1: 3 findings
- codex-plan r1 F1 [blocker] The engine check and the ledger check could validate different inputs => fixed (step 4 requires the runner, descriptor and pin in the working tree to equal the exact head)
- codex-plan r1 F2 [blocker] The model cases left refusal precedence untested => fixed (step 2 adds probe-only starts with overlapping refusals)
- codex-plan r1 F3 A resolvable push predecessor can lack a common ancestor => fixed (step 4 requires merge-base before comparing)
- codex-plan r2: 2 findings
- codex-plan r2 F1 [blocker] Probe-only dispatched starts could fail the progress check => fixed (step 2 keeps their terminal transitions)
- codex-plan r2 F2 The green run did not report its fairness assumption => fixed (step 2 report metadata, step 3 CLI and MCP check)

### Diff review follow-up

- Step 4, fixed: `.github/workflows/test.yml` supplies the PR head SHA and the
  non-PR event SHA separately. A PR with no head SHA fails commit validation
  even when the base and checked-out commit are valid. The regression in
  `tests/test_card_lifecycle_model.py` resolves the workflow's environment
  expressions before invoking its shell step.
- Step 3, needs the owner: `verify/history.tsv` records runs at `1b0edd5` and
  `8d08fac`. `git merge-base --is-ancestor <sha> HEAD` exited 1 for each, and
  `git for-each-ref --contains <sha>` exited 0 with no refs for either. The
  owner needs to decide how to publish the original commits or regenerate the
  evidence sequence on reachable revisions while honoring the approved
  append-only history requirement.

Test evidence (using a disposable copy of the backend virtualenv with the
plan's `factory-cli` pin installed):

- Red before the workflow fix: `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_card_lifecycle_model.py::test_gate_refuses_a_missing_pull_request_head`
  exited 1 with 1 failed and 1 warning. The workflow exited 0 and printed
  `Verification ledger passed`. The same command after the fix exited 0
  with 1 passed and 1 warning.
- Green: `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_card_lifecycle_model.py tests/test_card_intake.py`
  exited 0 with 65 passed and 1 warning.
- `apps/backend/.venv/bin/ruff check tests/test_card_lifecycle_model.py` exited 0
  with 0 findings.
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q` exited 1
  with 2 failed, 1681 passed, 1 skipped and 2 warnings. Both failures were in
  `tests/test_ratchet_foreign_errors.py` because the `mypy` on `PATH` could
  not load `pydantic.mypy`.
- `PATH="$PWD/apps/backend/.venv/bin:$PATH" PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_ratchet_foreign_errors.py`
  exited 0 with 3 passed and 1 warning. The full suite ran once.
- `git diff --check` exited 0 with 0 findings.

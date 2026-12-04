---
status: approved
approved_digest: f8b77f897f4466c0
intent_digest: 1345a09d0244bc38
issue: 617
intent: intent/2026-12-04-617-card-lifecycle-model.md
---

# Spec for bounded checking of CFactory card decisions

## Design

### Model and production boundary

Use Factory's registered `cfactory-card-lifecycle` model descriptor at
`scripts/models/cfactory-card-lifecycle.json` and fixed runner at
`scripts/model_check_cfactory_card.py`. Construct real CFactory `Card` and
`WorkItem` values from immutable model state with fixed test identifiers and
timestamps. Call `cfactory.card_intake.refuse_reason`, `pending_stages` and
`card_status_for` directly. Compute the expected decisions separately from
the documented rules and check the returned refusal or projection. A missing
refusal, unexpected refusal code, wrong pending set or wrong projected status
is a model failure. Read-only admission probes may revisit states.

Use these finite inputs and actions:

- Three stage slots in production plan, code, test order. Represent each
  record as absent, queued, dispatched, done or failed and model an upstream
  slice as absent, running, completed, failed or stuck. Use the production
  stage and record constants to construct inputs and explicit representative
  upstream statuses to drive the production taxonomy.
- Use named initial cases for a plan-code-test sequence, a build-only card and
  a plan status without a build verdict. Vary presence of a tier, project and
  correlation. Include focused initial cases with a completed build and no
  correlation, and correlated work without a completed build, so each test
  prerequisite is checked independently. These are declared model inputs.
- In each reached state, probe admission for each stage. Check the ordered
  refusal rules of missing tier, a repeat of the same dispatched stage, test
  without both correlation and a completed build, and code or test without a
  project. Treat production `None` as admission, with no mutation of the
  observed card. This checks the helper's decision, including cases where the
  surrounding orchestration would not request a dispatch.
- Use explicit modeled dispatch and upstream outcome actions for the sequence.
  Move the next eligible queued stage to dispatched, establish or preserve
  correlation, and model running, completion, failure and stuck inputs for
  that dispatched stage. A completion settles its record and makes a later
  queued stage eligible. Failure or stuck settles it as failed and stops new
  sequence dispatches. Keep an explicit wait transition. These transitions
  describe inputs to the production decision helpers. Store writes, remote
  dispatch, manual board moves and retries remain outside the model.
- Verify the expected pending set and projection on every reachable state.
  With no upstream slice, projection is absent. Where slices coexist, prefer
  test, then code, then plan. A selected failed or stuck slice projects to
  `blocked`; a running stage or completed plan projects to `in_progress`;
  a completed code or test projects to `done` only when no stages are
  queued or dispatched. Exercise both build-only and full-sequence verdicts.
- For each dispatched stage, declare progress toward that stage's terminal
  event under weak fairness for its continuously enabled terminal outcome
  group. Group success, failure and stuck as ways to settle an in-flight
  stage. Check board verdict on the resulting states. Do not infer that
  missing configuration will be supplied or that queued work is eventually
  dispatched. Report the fairness assumption and leave progress undecided
  when the shared checker reaches a limit.

### Engine identity and evidence

- Pin the test-only Factory package to
  `c18105585ecaf0064d3632082cf9fbb6ea41aa0a` in
  `scripts/models/requirements-model-check.txt`, included from
  `tests/requirements-test.txt`. Use the same test environment for the
  `factory` recorder and child `python3 -I`. The model adds no production
  service dependency.
- Commit the version-1 descriptor and expected SHA-256 digests from the
  pinned Factory revision. The digests are
  `176db8e4cdfe2a0a3494841be11bffc415fd7506cb4c76372ad53d05564fd505`
  for `model_checker.py` and
  `34cd829a0622050dfeb46942d11774a4e2799aee88d2f67199586733e73a9691`
  for `model_report.py`. Before exploration, verify the installed
  distribution's VCS provenance, package subdirectory and actual engine
  bytes. Verify that the imported modules match those bytes and that the
  CFactory decision and status taxonomy modules resolve under the snapshot's
  `apps/backend/cfactory/`, including the vendored status classifiers.
  Refuse a mismatch. Include the matched engine commit, interpreter and
  installed relevant dependency versions in the shared structured report.
  The existing dependency ranges remain a runtime qualification.
- Register `model-cfactory-card-lifecycle` at exhaustive level with the
  exact runner argv `python3 -I scripts/model_check_cfactory_card.py`. Cover
  the descriptor, runner, requirements pin, `card_intake.py`, `cards.py`,
  `models.py`, `status_taxonomy.py` and the vendored
  `cfactory/_contracts/factory_contracts/` package. Record a failing control
  from a disposable checkout with a focused production admission or
  projection defect. Commit that evidence and then run the pinned
  `factory verify run` from the committed CFactory worktree to record the
  exhaustive green event. Ad hoc CLI and MCP checks return reports without
  writing the ledger.
- Add a data-only ledger check to the existing Backend pytest workflow. Use
  the pinned validator and enough Git history to validate the exact PR base
  and proposed head before merge. Pass SHAs as environment values, resolve
  both to commit objects, and run the check-only verifier. On pushes with a
  known predecessor, check the pushed revision against it. A reusable
  invocation without a base comparison still verifies the engine and the
  recorded model's current evidence without executing the model. Keep
  production-model exploration local. Preserve the existing backend and
  frontend CI requirements.

## Alternatives rejected

- Duplicate the checker or CFactory policy in a standalone script. The shared
  engine and real policy calls keep the checked behavior attributable.
- Test only the final board status. That can miss a wrong refusal, an
  incorrect intermediate verdict or an in-flight stage that can stall.
- Let the model dispatch to live services. Modeled inputs are sufficient to
  exercise these decisions and keep the check repeatable.

## Risks

The exhaustive result covers the declared finite model and its runtime
versions. Fairness describes the modeled delivery of terminal events. It
cannot prove that a remote service delivers them. The model covers admission
and projection, while integration tests still cover storage and orchestration.

## Verification

- Check all four ordered refusal reasons, accepted admission, per-stage
  progress, pending stages, visible slice precedence and both build-only and
  full-sequence terminal projection. Verify tier, project and correlation
  edge cases and inspect a replayable shortest trace for the planted defect.
- Run the complete default-budget model through the committed local CLI and
  bound MCP tool. Run a deliberately lower bound and confirm the result
  leaves progress undecided. Verify a wrong revision, module digest or source
  path is rejected.
- Confirm the red record and subsequent exhaustive green event satisfy the
  hub validator. Change one covered file in a disposable Git head and confirm
  the hosted-equivalent data-only check reports stale evidence without running
  the model. Run the existing CFactory backend suite and required dev PR CI.

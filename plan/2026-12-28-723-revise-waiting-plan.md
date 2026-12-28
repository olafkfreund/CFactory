---
status: approved
issue: 723
spec: spec/2026-12-28-723-revise-waiting-plan.md
tiers:
  1: "heavy — concurrency: a write in two services, guarded against an approval in between"
  2: "heavy — security: role, repository and linked-issue checks, and the audit entry"
  3: "heavy — security: exposes the write on MCP and REST with scope checks"
  4: "light — guide and API text"
reviewers:
  - codex (plan)   # the order of the two writes and the unclear answers
  - codex (diff)   # a provider other than the implementer
files:
  - intent/2026-12-28-723-revise-waiting-plan.md
  - spec/2026-12-28-723-revise-waiting-plan.md
  - plan/2026-12-28-723-revise-waiting-plan.md
  - apps/backend/cfactory/actions.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/routes_cards.py
  - apps/frontend-web/src/api-contract.json   # generated
  - openapi.yaml
  - docs/guides/planning-board.md
  - tests/test_card_plan_revise.py
  - tests/cards_harness.py
  - tests/test_mcp.py
  - tests/test_mcp_board_tools.py
  - tests/test_card_pfactory_event.py
  - tests/test_board_parity.py
  - tests/test_card_access.py
  - tests/test_investigation_guards.py
dependencies: []
---

# Plan: revise a plan that is waiting for approval (#723)

One read and one write, over REST and MCP. The build and the test get the **card's** text
(`card_intake._brief`), so the write changes the card first and then the waiting PFactory
plan. The new plan needs its own approval. PFactory#1316 adds the guard and is deployed
first. The manager does all steps in order. PR to `dev`.

**Read:** `GET /api/cards/{card_key}/plan`, `cfactory_get_card_plan` (scope read, role
viewer). Input `repository_id`, `run_id`. Answer: `run_id`, `revision`, `stage_status`,
`plan` (`status`, `title`, `description`, `criteria`), `card_description`, `version`,
`revisable`, `reason`. `version` is a SHA-256 over PFactory's `plan_version` and the card
description, null without a `plan_version`.

**Write:** `POST /api/cards/{card_key}/actions/revise-plan`, `cfactory_revise_plan` (scope
write, role member). Input `repository_id`, `run_id`, `expected_revision`,
`expected_version`, `description` (the whole new card description, not blank).

The order: reserve the attempt, read the plan, write the description, send the plan,
remove the reservation.

| Outcome | Meaning | `card_updated` |
|---|---|---|
| `revised` | PFactory planned the new text; the answer has the new `version` and `revision` | true |
| `refused` | nothing was written; `reason` says why | false |
| `card_only` | PFactory answered `plan_mismatch`: the plan was left as it was | true |
| `unconfirmed` | any other answer: read the plan again | true, null when the card or issue write was unclear |

Refusal reasons: `run_not_found`, `already_terminal`, `revision_mismatch`,
`revise_in_progress`, `not_waiting`, `no_upstream_id`, `plan_unreadable`,
`pfactory_too_old`, `version_mismatch`, `description_conflict`.

Accepted by the owner with the spec: when the old plan is approved between the two writes,
it stays approved and the build gets the new card text. The answer says so.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a caller can read the waiting plan, its status and an id of that version | read tests of steps 1 and 3 | pre-merge |
| O2 card and plan hold the same new text and PFactory plans again | the `_brief` test of step 2, and PFactory#1316 O2 | pre-merge |
| O3 the new plan waits for its own approval | the no-approve, no-dispatch and event tests of step 2, and PFactory#1316 O2 | pre-merge |
| O4 a plan approved, emitted or changed after the read is left as it is, with the reason | mismatch, stop and two-revise tests of steps 1 and 2, and PFactory#1316 O3 | pre-merge |
| O5 a partial or unclear result is never called revised | the answer table of step 1 and the unclear issue write of step 2 | pre-merge |
| O6 an older PFactory means no change and a clear message | the no-`plan_version` test of step 2 | pre-merge |

## Steps

Each step starts with its failing test in `tests/test_card_plan_revise.py`, using the fake
PFactory of `tests/cards_harness.py`. Record the failure before the code.

1. `apps/backend/cfactory/actions.py` and `card_intake.py`: the reservation and the two
   PFactory calls.
   - `actions.py` line 84: add `revise_plan` to `ActionKind`, not to `PROPOSERS`.
   - `card_intake.py`, beside `_discard_plan` (line 1701):
     - `reserve_revise(store, card, ...)`: one `update_stage_runs` write that uses `_find`
       with its strict types, raises the revision and sets `revising: {id, at}`. A marker
       older than 120 seconds counts as gone.
     - `release_revise(store, card, id)`: removes the marker only when it is ours, past
       `_merge_run`, like `_release_stop`.
     - `_reserve_stop` (line 1529): a live marker answers `revise_in_progress`.
     - `read_plan(card, entry)`: GET `PF_SESSION` through `execute_action`. A failed call or
       a body without a status is `plan_unreadable`.
     - `card_plan_version(plan_version, description)`: hash a JSON list of the two.
     - `send_revision(card, entry, plan_version)`: POST `PF_SESSION_PROCESS` with
       `text: _brief(card)` and `expected_version`. `revised` needs `relay["ok"]`, status
       `processed` and a non-empty string `plan_version`. Only a 409 whose `detail.code` is
       `plan_mismatch` is `card_only`. All else is `unconfirmed`.
   - Tests: the refusal table; a stop before and during a revise; a second revise; an expired
     marker; a release that finds another marker or a settled stage; the answer table (200
     with `success: false`, another status or no version, string 409, 422, 500, 502,
     time-out, non-JSON).
   → verify by `PYTHONPATH=apps/backend pytest tests/test_card_plan_revise.py tests/test_card_stage_actions.py`
   Deps: none
   Traps: quote the session id in the path as `_discard_plan` does. Do not retry a send. The
   marker must not reach `history` or the public stage entry.
   Skills: none
2. `apps/backend/cfactory/card_ops.py`: `get_card_plan` and `revise_card_plan`, beside
   `stop_card_stage` (line 1124).
   - Both use `_stage_card(..., "plan", access, role)`: viewer to read, member to write.
   - `revise_card_plan`: reserve, read, status `processed`, `plan_version` present, version,
     description write, send, release (in a `finally`), one audit entry `revise_card_plan`
     with PFactory's status code, `ok` only for `revised`.
   - The description write does not call `update_card`. It calls `_prepare_card_patch` and
     `_push_description` for the roles and the linked issue, then `store.update` with a
     `prepare` that refuses when the description, issue, repository or marker is not the one
     read. No `_github`, no `_intake`. An equal description skips all of it, after the role
     check. `DescriptionNotSavedError` before the issue write is `refused`; an unclear issue
     write, or a changed card after a written issue, is `unconfirmed` with
     `card_updated: null`.
   - Tests: the text sent equals `_brief` of the saved card, also when the git host returned
     another body; another version, an approved plan or no `plan_version` leaves the card, the
     issue and the plan untouched; a card changed between the read and the write; a card
     changed after a good issue write; an accepted issue write with a lost answer; an empty
     (`None`) stored description; `plan_mismatch` during the send; a repeat with the same
     description leaves `updated_at` as it was and only sends the plan; no approve call, no
     issue created and no dispatch for a `ready` card of tier `low`, in tenant and in grants
     mode; a viewer, another tenant, another repository and an investigation card.
   - `tests/test_card_pfactory_event.py`: a progress event, a failed end, a real end and a
     poll delivered while a revise is paused; only the real end advances queued code, and the
     release does not undo it.
   → verify by `PYTHONPATH=apps/backend pytest tests/test_card_plan_revise.py tests/test_card_access.py tests/test_card_pfactory_event.py`
   Deps: 1
   Traps: `store.update(expected=...)` compares the whole card, so a stage event would look
   like a conflict; use `prepare`. `update_card` itself does not change.
   Skills: none
3. `routes_cards.py` and `mcp.py`: the two routes and tools.
   - Routes beside `stop_card_stage` (line 606), through `_run_identity_call`, body with
     strict types like `StopStageBody`. A refusal is a 200 with `outcome: "refused"`, as for
     a stop; MCP answers the same.
   - `mcp.py`: tool entries by line 536, `TOOL_SCOPES` by 1305, handlers by 1866 and 2009. A
     missing `repository_id` is passed as `""`, never null.
   - Tests: a reader may use the read and not the write, on REST and MCP. Add the write to the
     mutation list in `tests/test_mcp_board_tools.py` (line 164).
   - Add both to `BOARD_OPERATIONS` in `tests/test_board_parity.py` (line 112), and to the
     lists in `tests/test_mcp.py` and `tests/test_investigation_guards.py`.
   - Regenerate `apps/frontend-web/src/api-contract.json` with `scripts/dump_api_contract.py`.
   → verify by the Tests command
   Deps: 2
   Traps: the tool text says that a linked issue's body changes and that the plan needs a
   new approval. Plan text is returned as data.
   Skills: none
4. `docs/guides/planning-board.md`: a section "Changing a plan that waits" after "Stopping a
   plan" (line 403), the REST and MCP tables (lines 161 and 244); `openapi.yaml`: both paths.
   Name the four outcomes, what to do after `card_only` and `unconfirmed`, and that a
   rejected or failed plan is stopped or planned again instead.
   → verify by loading the YAML and reading the section
   Deps: 3
   Traps: none
   Skills: none

## Post-merge

1. With the owner's OK: release and deploy PFactory with #1316, then CFactory.
2. On a disposable card in production, read the waiting plan, revise it, read it back, and
   see that it waits for approval. Approve a second card's plan after the read and see the
   revise refused with `version_mismatch` or `not_waiting`. Discard both.
3. Rewrite the RFactory#218 plan on top of the two tools.

## Tests

`PYTHONPATH=apps/backend pytest tests/test_card_plan_revise.py tests/test_mcp.py tests/test_mcp_board_tools.py tests/test_board_parity.py tests/test_card_access.py tests/test_investigation_guards.py tests/test_card_stage_actions.py tests/test_card_pfactory_event.py`,
then the whole suite, all pass. `scripts/dump_api_contract.py --check` passes. Ruff and
`mypy --strict` add no findings on the changed files. `npm run typecheck` and
`npm run build` pass.

## Rollback

Revert the PR. No data or schema change. Text already saved on cards and issues stays.

## Deviations

- Step 1: a refusal can also be `stop_in_progress` (a stop came first), as a stop answers it.
- Step 2: a refusal can also be `blank_description`. `unconfirmed` has the reason
  `revise_expired` when the 2 minutes ran out before the send.
- Step 2: a repeat with the same description does change the card's `updated_at`, because
  taking and giving back the reservation writes the stage record. The test shows instead that
  neither the card's text nor the issue is written.
- Step 1: while a revise runs, `revising` (an id and a time) is visible in the card's
  `stage_runs`, like the stop's own times are. It is not in `history` or in the answer for one
  stage run. No call takes the id. Hiding it needs `cards.py`, which is not in `files:`.
- Step 3: both MCP tools take the caller's project role, as REST does, and run in the thread
  pool. The older card tools do neither.
- Step 1: `verify/ledger.tsv` and `verify/history.tsv` are changed too and are not in `files:`.
  Any change to `card_intake.py` makes CI ask for a new run of the card model.
- Step 3: `BOARD_TOOL_MARKERS` in `tests/test_board_parity.py` got `revise_plan`: the tool
  name has none of the older markers.
- Step 1: `version` also covers the card's linked issue. Found in the plan review of RFactory
  #218: a card linked to another issue after the read would have had the text written there.

## Evidence

- 1 red: `pytest tests/test_card_plan_revise.py` → 40 failed, on the unchanged code
- 1: `pytest tests/test_card_plan_revise.py tests/test_card_stage_actions.py tests/test_card_stage_rerun.py tests/test_card_stage_discard_status.py` → 206 passed
- 1: `factory verify run model-cfactory-card-lifecycle` → holds
- 2 red: `pytest tests/test_card_plan_revise.py` → 27 failed, 40 passed, with dev's `card_ops.py`
- 2: `pytest tests/test_card_plan_revise.py tests/test_card_pfactory_event.py` → 107 passed
- 2: `pytest tests/test_card_plan_revise.py` with one guard removed at a time → 4 failed without the check of the card at the write, 2 without the version check, 1 without the stop refusal
- 3 red: `pytest tests/test_card_plan_revise.py -k 'surfaces or left_out'` → 3 failed, with dev's `routes_cards.py` and `mcp.py`
- 3: `pytest tests/test_*.py` → 2961 passed, 1 skipped, 4 failed; run over 24 processes at once. Two of the 4 pass alone (`test_hub_client_copy.py`, `test_needs_you.py`); the two in `test_ratchet_foreign_errors.py` fail on dev too
- 3: `python scripts/dump_api_contract.py --check` → up to date
- 3: `ruff check` and `mypy --strict` on the changed files → no new findings
- 3: `npm run typecheck`, `npx vite build` and `npx vitest run` → pass, 407 tests, with the locked packages
- 4: `python -c "yaml.safe_load(open('openapi.yaml'))"` → loads, 42 paths
- O1: `pytest tests/test_card_plan_revise.py` → 71 passed, the read tests among them
- O2: `pytest tests/test_card_plan_revise.py` → 71 passed, the `_brief` tests among them
- O3: `pytest tests/test_card_plan_revise.py tests/test_card_pfactory_event.py` → passed, no approve, dispatch or issue call
- O4: `pytest tests/test_card_plan_revise.py` → 71 passed, the mismatch, stop and second-revise tests among them
- O2: `pytest tests/test_plan_process_expected_version.py` → 62 passed in PFactory at c7018c53; the whole text is replaced and planned again
- O3: `pytest tests/test_plan_process_expected_version.py` → 62 passed in PFactory at c7018c53; a revised plan has no approval
- O4: `pytest tests/test_plan_process_expected_version.py` → 62 passed in PFactory at c7018c53; an approved, emitted or changed plan answers 409 and is left as it is
- O5: `pytest tests/test_card_plan_revise.py` → 71 passed, the answer table and the unclear issue write among them
- O6: `pytest tests/test_card_plan_revise.py` → 71 passed, `pfactory_too_old` among them
- 1 red: `pytest tests/test_card_plan_revise.py -k linked_to_another` → 1 failed, the revise was sent, before `version` covered the issue
- 1: `pytest` on the seven test files that name the new calls → 281 passed, with the issue in `version`

## Review triage

- codex-plan r1: 7 findings
- codex-plan r1 F1 [blocker] A stop can win and the revise still writes the card => fixed (spec/2026-12-28-723-revise-waiting-plan.md)
- codex-plan r1 F2 [blocker] Two revises can leave card and plan with different texts => fixed (spec/2026-12-28-723-revise-waiting-plan.md)
- codex-plan r1 F3 update_card can sync an issue, start a build and always writes => fixed (spec/2026-12-28-723-revise-waiting-plan.md)
- codex-plan r1 F4 No test for events and polls during a revise => fixed (plan/2026-12-28-723-revise-waiting-plan.md)
- codex-plan r1 F5 A partial or unclear issue write is not defined => fixed (spec/2026-12-28-723-revise-waiting-plan.md)
- codex-plan r1 F6 A 200 with success false would count as revised => fixed (plan/2026-12-28-723-revise-waiting-plan.md)
- codex-plan r1 F7 Scope tests and the O3 proof are incomplete => fixed (plan/2026-12-28-723-revise-waiting-plan.md)
- codex-diff r1: 8 findings
- codex-diff r1 F1 [blocker] The MCP tool writes without a human click => rejected: the owner approved this MCP write in the spec; it needs a write scope and never approves a plan, like the existing plan, code and stop tools
- codex-diff r1 F2 [blocker] The MCP plan tools ignore project grants => fixed (8daa361)
- codex-diff r1 F3 [blocker] The plan tools block the MCP event loop => fixed (8daa361)
- codex-diff r1 F4 A card deleted after the issue write answers "no card" => fixed (8daa361)
- codex-diff r1 F5 A failed issue read is reported as an unclear write => rejected: both raise the same error in github_sync.py, which is not in this plan; the answer errs on the safe side and asks to read again
- codex-diff r1 F6 A refusal after the hold is not audited => fixed (8daa361)
- codex-diff r1 F7 The reservation is visible in public card responses => rejected: recorded as a deviation; no call takes the id, and stage_runs already shows the stop's own times
- codex-diff r1 F8 O2 to O4 need PFactory's own evidence => fixed (plan/2026-12-28-723-revise-waiting-plan.md)

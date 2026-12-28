---
status: draft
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
`revisable`, `reason`. `version` is a SHA-256 over PFactory's `plan_hash` and the card
description, null without a `plan_hash`.

**Write:** `POST /api/cards/{card_key}/actions/revise-plan`, `cfactory_revise_plan` (scope
write, role member). Input `repository_id`, `run_id`, `expected_revision`,
`expected_version`, `description` (the whole new card description, not blank).

| Outcome | Meaning | `card_updated` |
|---|---|---|
| `revised` | PFactory planned the new text; the answer has the new `version` | true |
| `refused` | nothing was sent to the plan; `reason` says why | false |
| `card_only` | PFactory answered `plan_mismatch`: the plan was left as it was | true |
| `unconfirmed` | time-out, gateway error or any other answer: read the plan again | true |

Refusal reasons: `run_not_found`, `already_terminal`, `revision_mismatch`,
`not_waiting`, `no_upstream_id`, `plan_unreadable`, `pfactory_too_old`,
`version_mismatch`, `description_conflict` and the other codes the card write gives.
When the issue body was written and the card then changed, `detail` passes on that
sentence of `update_card`.

Accepted by the owner with the spec: when the old plan is approved between the two writes,
it stays approved and the build gets the new card text. The answer says so.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a caller can read the waiting plan, its status and an id of that version | read tests of steps 1 and 3 | pre-merge |
| O2 card and plan hold the same new text and PFactory plans again | the `_brief` test of step 2, and PFactory#1316 O2 | pre-merge |
| O3 the new plan waits for its own approval | the no-approve and no-dispatch test of step 2 | pre-merge |
| O4 a plan approved, emitted or changed after the read is left as it is, with the reason | mismatch tests of step 2, and PFactory#1316 O3 | pre-merge |
| O5 a partial or unclear result is never called revised | the answer table test of step 1 | pre-merge |
| O6 an older PFactory means no change and a clear message | the no-`plan_hash` test of step 2 | pre-merge |

## Steps

Each step starts with its failing test in `tests/test_card_plan_revise.py`, using the fake
PFactory of `tests/cards_harness.py`. Record the failure before the code.

1. `apps/backend/cfactory/actions.py` and `card_intake.py`: the two PFactory calls.
   - `actions.py` line 84: add `revise_plan` to `ActionKind`, not to `PROPOSERS`.
   - `card_intake.py`, beside `_discard_plan` (line 1701):
     - `waiting_plan_refusal(entry, repository_id, run_id, revision)`: the reason code or
       None, using `_find` with its strict types. Only a current attempt in `dispatched`
       with a session id passes.
     - `read_plan(card, entry)`: GET `PF_SESSION` through `execute_action`. A failed call or
       a body without a status is `plan_unreadable`.
     - `plan_version(plan_hash, description)`: hash a JSON list of the two, so the
       border between them is part of the hash.
     - `send_revision(card, entry, plan_hash)`: POST `PF_SESSION_PROCESS` with
       `text: _brief(card)`, `expected_plan_hash`, `expected_status: "processed"`. Only a 200
       whose body has status `processed` and a `plan_hash` is `revised`. Only a 409 whose
       `detail.code` is `plan_mismatch` is `card_only`. All else is `unconfirmed`.
   - Tests: the refusal table; the answer table (200 with another status, 200 without a
     hash, string 409, 422, 500, 502, time-out, non-JSON); the version changes with either
     input and not otherwise.
   → verify by `PYTHONPATH=apps/backend pytest tests/test_card_plan_revise.py`
   Deps: none
   Traps: quote the session id in the path as `_discard_plan` does. Do not retry a send.
   Skills: none
2. `apps/backend/cfactory/card_ops.py`: `get_card_plan` and `revise_card_plan`, beside
   `stop_card_stage` (line 1124).
   - Both use `_stage_card(..., "plan", access, role)`: viewer to read, member to write.
   - `update_card` (line 633) gets the keyword `expected_description`. When given, and the
     current card's description differs, or `store.update(expected=current)` finds a changed
     card, raise `DescriptionNotSavedError("description_conflict", ...)` before the retry
     path writes. When the issue body was already written, keep the sentence that says so.
   - `revise_card_plan`: refusal check, read, status `processed`, `plan_hash` present,
     version, then `update_card` with `CardUpdate(description=...)`, then `send_revision`
     with the **returned** card, then one audit entry `revise_card_plan` for the plan call
     with PFactory's status code, `ok` only for `revised`.
   - Tests: the text sent equals `_brief` of the saved card, also when the git host
     returned another body; another version, an approved plan or no `plan_hash` leaves the
     card, the issue and the plan untouched; the card changes between the read and the
     write: refused, no plan call; `plan_mismatch` during the send gives `card_only`; a
     second call with the same description and the new version sends the plan and does not
     change the card; no approve call and no stage dispatch, also for a `ready` card with
     tier `low`; a viewer, another tenant and a card in another repository are refused; an
     investigation card is refused.
   → verify by `PYTHONPATH=apps/backend pytest tests/test_card_plan_revise.py tests/test_card_access.py`
   Deps: 1
   Traps: `update_card` ends in `_intake`, which may dispatch a `ready` card; if the test
   shows it does, refuse such a card before the write and record it as a deviation. The
   default path of `update_card` must not change for other callers.
   Skills: none
3. `routes_cards.py` and `mcp.py`: the two routes and tools.
   - Routes beside `stop_card_stage` (line 606), through `_run_identity_call`, body with
     strict types like `StopStageBody`. A refusal is a 200 with `outcome: "refused"`, as for
     a stop; MCP answers the same.
   - `mcp.py`: tool entries by line 536, `TOOL_SCOPES` by 1305, handlers by 1866 and 2009. A
     missing `repository_id` is passed as `""`, never null.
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

`PYTHONPATH=apps/backend pytest tests/test_card_plan_revise.py tests/test_mcp.py tests/test_board_parity.py tests/test_card_access.py tests/test_investigation_guards.py tests/test_card_stage_actions.py`,
then the whole suite, all pass. `scripts/dump_api_contract.py --check` passes. Ruff and
`mypy --strict` add no findings on the changed files. `npm run typecheck` and
`npm run build` pass.

## Rollback

Revert the PR. No data or schema change. Text already saved on cards and issues stays.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

None yet.

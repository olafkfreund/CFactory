---
status: approved
issue: 667
spec: spec/2026-12-23-667-dispatch-receipt.md
coders:
  1: codex # heavy and small tricky logic on the #584 locked write; a provider other than the manager, as the owner asked
  2: codex # heavy, and sequential after step 1 in the same Codex session, so its context stays warm
  3: codex # sequential after step 2; documents what steps 1 and 2 built
tiers:
  1: "heavy - receipt ownership rides on concurrent locked writes and decides which run a later stop cancels"
  2: "heavy - access control: run identities must not leave before the current card passes the viewer check, on replies and refusals"
  3: "light - one sentence per tool description and one guide section, checked by a per-tool test"
reviewers:
  - codex (plan) # default plan reviewer; the task has a heavy step
  - agy (diff) # agy implements no step of this plan, so it does not share Codex's blind spots
files:
  - intent/2026-12-23-667-dispatch-receipt.md
  - spec/2026-12-23-667-dispatch-receipt.md
  - plan/2026-12-23-667-dispatch-receipt.md
  - apps/backend/cfactory/card_intake.py # _write_runs, _send, start_sequence
  - apps/backend/cfactory/card_ops.py # StageRefusedError, _intake, _finish_stage_action
  - apps/backend/cfactory/cards.py # Card private attribute
  - apps/backend/cfactory/mcp.py # card write replies, refusal payload, tool descriptions
  - apps/backend/cfactory/routes_cards.py # 409 detail of the stage action routes
  - tests/test_dispatch_receipt.py # new
  - docs/guides/planning-board.md # "Dispatch receipt" section
dependencies: []
---

# Plan: dispatch receipt (CFactory#667)

Self-contained summary of the spec decisions. Ships in one branch and one PR with
`plan/2026-12-23-668-create-card-description.md`; base branch `dev`.

**The reply key.** Top-level `dispatch_receipt` on every surface. `null` when the
call started and queued nothing. Otherwise a non-empty list in sequence order
(plan, code, test) of exactly
`{"stage", "run_id", "revision", "repository_id", "status"}`, where `status` is
`dispatched` or `queued`, `repository_id` is an int or `null`, and `revision` is
the revision this call wrote. The stop call maps an item as: `stage`, `run_id`
and `repository_id` as they are, `revision` as `expected_revision`, plus the card
key. An item only addresses the attempt; whether the upstream can cancel it
stays the stop tool's answer (`stopped`, `stop_accepted` or a refusal such as
`upstream_stop_unsupported` for a dispatched plan).

**Where it comes from.** Only from the card that the call's own locked
`_write_runs` returned, and only for stage entries that write applied. Never from
`store.get`. An entry counts when its status is `dispatched` or `queued`, its
`run_id` is a str and its `revision` an int; nothing is synthesized.

**Not in a receipt.** A failed dispatch, a superseded write, a stop in flight, an
"already dispatched" or "already complete" no-op, a refusal with nothing queued.

**Visibility.** A non-null receipt leaves `card_ops` only after the card was read
again and passed the viewer-role check, on a normal reply and on a refusal. When
the card is gone the receipt is null.

**Refusals.** A stage refusal keeps its shape (`{"error", "reason"}` over MCP,
`{"reason", "message"}` in the REST 409 detail) and gains `dispatch_receipt` only
when it is non-null, which is a run refused after its queue write. On an error
reply an absent key means no receipt. Investigation-card refusals and
`cfactory_get_card_stage_run` errors are unchanged.

**One behaviour change.** Two callers that dispatch the same queued attempt: the
one whose write was dropped now gets `dispatched: false`, `ok: false` and the
existing "superseded: the stage changed while it was being dispatched" reason.
Everything else is additive.

**Card writes.** The receipt leaves `card_ops` on a non-persisted private
attribute of `Card` (like `_issue_intent`), so `Card`'s fields, the stored row,
card reads and the REST `POST`/`PATCH /api/cards` responses do not change. Only
the MCP card write handlers add the key.

**Suggestions.** Codex and agy both chose the flat list and leaving a failed
dispatch out. Taken from Codex: the same-queued-attempt race, and queued items
carried through a refusal. Taken from agy: the private attribute, queued items
surviving a failed first stage, and tests for the plan and test tools. Not taken
from Codex: a second return value plus a REST write model (more callers changed
than the MCP consumer needs), and a separate PR for #668 (the lead ships both in
one).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The stage tools and their REST twins reply `dispatch_receipt`: null or a non-empty list of the five-key items | `tests/test_dispatch_receipt.py -k "stage_reply"` | pre-merge |
| O2 A receipt names only attempts this call's own locked write recorded; a dropped write gets null and `dispatched: false` | red tests `-k "same_queued_attempt"` and `-k "replaced_before_reply"`, failing on a73242b and passing after | pre-merge |
| O3 `cfactory_run_card` lists queued stages too, also when the first stage fails or is refused after the queue write | `tests/test_dispatch_receipt.py -k "sequence"` | pre-merge |
| O4 MCP create, update and move reply `dispatch_receipt`; the stored card and card reads do not change | `tests/test_dispatch_receipt.py -k "card_write"` and the unchanged `tests/test_cards_api.py` | pre-merge |
| O5 An item addresses exactly one attempt in `cfactory_stop_card_stage`: a queued code item answers `stopped`, a dispatched code item `stopped` or `stop_accepted`, and no other attempt changes | `tests/test_dispatch_receipt.py -k "round_trip"` | pre-merge |
| O6 The tool descriptions and the planning-board guide describe the receipt | `tests/test_dispatch_receipt.py -k "tool_descriptions"` (each of the seven tools by name) and `grep -c dispatch_receipt docs/guides/planning-board.md` at least 3 | pre-merge |
| O7 The deployed MCP returns `dispatch_receipt` from `cfactory_code_card` | the lead's call on a test card after the promotion to main and the deploy | post-merge |

## Steps

Set once: `PY=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin` (the
worktree has no venv of its own; `PYTHONPATH=apps/backend` makes the worktree's
code win).

1. `apps/backend/cfactory/card_intake.py:584-628, 677-784, 933-1010` and new
   `tests/test_dispatch_receipt.py`: the receipt at its source.
   - `_write_runs` gets keyword `applied_names: list[str] | None = None` (the
     closure already has a local boolean `applied`; do not shadow it). Inside
     `mutate`: clear it first, append each stage name whose merge was applied,
     and clear it again on the `return None` branch (nothing written). With some
     updates dropped and `all_or_nothing` off, it holds only the merged names.
   - Add a helper (about ten lines) that takes the card `_write_runs` returned and
     the applied names and returns the items of the summary above, in `SEQUENCE`
     order.
   - `_send`: pass `applied_names` to the `DISPATCHED` write (line 750). When
     `stage.value` is not in it, return the existing superseded result of lines
     770-777. Otherwise add `"receipt": [item]` to the success result. The
     `FAILED` write (line 721) and the early stop-in-flight return add nothing.
   - `start_sequence`: pass `applied_names` to the queue write (line 992) and build the
     queued items from the returned card. After `dispatch_stage(todo[0])`, set the
     result's `receipt` to, per stage of `todo`: the `_send` item if there is one,
     else the queued item; the first stage's queued item is kept only when the
     result has `refused` set. Drop the key when the list is empty.
   - Tests in `tests/test_dispatch_receipt.py`, at the `card_intake` level with a
     `CardStore` on `tmp_path` and an `httpx.MockTransport` (see the fixtures in
     `tests/test_card_stage_actions.py:54-90`): `test_same_queued_attempt_*` (two
     `dispatch_stage` calls given the same card snapshot whose stage is queued:
     assert the SECOND first, `dispatched is False` with no `receipt`, then that
     the first returned a receipt), `test_write_runs_applied_names_*` (one stale
     and one fresh update in the same call, in both `all_or_nothing` modes),
     `test_sequence_*` for the queued items, a failing first stage (mock upstream
     500) and a refusal after the queue write (plan already `done` and no intake
     project, so code is the first stage owed and `no_intake_project` refuses
     it), and one for the no-ops.
   → verify by `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_card_stage_actions.py`
   Red: `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py -k same_queued_attempt`
   against a scratch copy of the a73242b `card_intake.py` must fail (the second
   call reports `dispatched: True`).
   Deps: none
   Traps: `mutate` runs inside the row lock and must not call the store. Assign a
   NEW dict to `stage_runs`, never edit in place. `_send` is also called by the
   sequence auto-advance; its callers must tolerate the new key. The per-file
   ruff and `mypy --strict` ratchet applies to `card_intake.py`. No emojis.
   Skills: none

2. `apps/backend/cfactory/cards.py:412-416`, `card_ops.py:109-121, 161-183,
   884-901`, `mcp.py:1592-1620, 2010`, `routes_cards.py:116-120`, and
   `tests/test_dispatch_receipt.py`: carry the receipt to the replies.
   - `cards.py`: on `Card`, add
     `_dispatch_receipt: list[dict[str, Any]] | None = PrivateAttr(default=None)`,
     a read-only `dispatch_receipt` property, and `with_dispatch_receipt(receipt)`
     returning the card with it set. Not a model field.
   - `card_ops.StageRefusedError`: optional third argument `dispatch_receipt`,
     default `None`.
   - `card_ops._finish_stage_action`: `receipt = result.pop("receipt", None)`
     first. Then read the card again and run `_require_card_role(card, access,
     "viewer")` BEFORE the refusal branch; when the card is gone set the receipt
     to `None`. Only then raise the refusal with the receipt, or return the reply
     with `"dispatch_receipt": receipt`. The receipt never comes from the re-read
     card. A refusal with no receipt must behave exactly as today (no audit
     entry, same error).
   - `card_ops._intake`: return the card with the `receipt` of the
     `maybe_dispatch` result attached.
   - `mcp.py` `_tool_create_card` and `_tool_update_card`: reply
     `{**card.model_dump(mode="json"), "dispatch_receipt": card.dispatch_receipt}`.
     The `StageRefusedError` payload (line 2010) gains
     `"dispatch_receipt": exc.dispatch_receipt` only when it is not `None`.
   - `routes_cards.py:116-120` (`_stage_action` only, not `_run_identity_call`):
     the 409 detail gains `"dispatch_receipt"` only when it is not `None`.
   - Tests over MCP and REST (reuse `client`, `act`, `act_mcp` and `payload` from
     the two existing test modules): `test_stage_reply_*` for plan, code, test and
     run on both transports; `test_replaced_before_reply_*` (wrap `store.get` so a
     second attempt is installed on the stage before `_finish_stage_action`
     re-reads: the receipt names the first attempt, `card.stage_runs` the
     second); `test_card_write_*` for create, update and move into `ready` with a
     tier (one item) and for backlog writes (`null`), plus
     `GET /api/cards/{key}` having no such key; `test_round_trip_*` stopping a
     dispatched code attempt and a queued code attempt from their items and
     leaving a later attempt untouched (map the item as the summary says; accept
     `stopped` or `stop_accepted` for the dispatched one); a refused run after
     the queue write carrying the items in the MCP error payload and the REST 409
     detail, while a refusal with nothing queued has no such key;
     `test_receipt_withheld_*`: in grants mode the card's project is reassigned,
     and in a second case the card is deleted, between the queue write and the
     reply, and no run identity reaches the caller on the reply or the refusal.
   → verify by `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_card_stage_actions.py tests/test_mcp_board_tools.py tests/test_board_parity.py tests/test_cards_api.py`
   Red: `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py -k replaced_before_reply`
   fails before this step (the reply has only `stage` and `card`).
   Deps: 1
   Traps: do not add a field to `Card` (`planning-card-conformance.yml` holds it to
   the hub contract). Keep every existing `_require_card_role(..., "viewer")`
   before a return. `tests/test_investigation_guards.py:190` asserts the
   investigation refusal body exactly; it must stay green untouched. The MCP
   refusal mapper also serves `cfactory_get_card_stage_run`. `_tool_update_card` backs three tools. The ratchet applies to
   all four backend files; `cards.py` and `mcp.py` are legacy hotspots.
   Skills: none

3. `apps/backend/cfactory/mcp.py:347-490` and `docs/guides/planning-board.md`
   (under "The MCP board tools", line 238): say it.
   - One sentence in the description of each of `cfactory_create_card`,
     `cfactory_update_card`, `cfactory_move_card`, `cfactory_plan_card`,
     `cfactory_code_card`, `cfactory_test_card` and `cfactory_run_card`: the
     reply's `dispatch_receipt` names the attempts this call started or queued, or
     is null, and is what `cfactory_stop_card_stage` takes.
   - `tests/test_dispatch_receipt.py`: `test_tool_descriptions_*` asserts
     `dispatch_receipt` in the description of each of the seven tools by name.
   - A "Dispatch receipt" subsection in the guide: the user story (stop exactly
     what your own write started), the item's five keys, the `null` cases, that a
     refusal carries the key only when stages were queued, a stop call example
     with the argument mapping, that a stale `revision` is refused with `revision_mismatch` and
     the attempt is read again with `cfactory_get_card_stage_run`, and that a
     superseded or failed dispatch may still have reached the upstream.
   → verify by `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_mcp.py tests/test_mcp_board_tools.py` and `grep -c dispatch_receipt docs/guides/planning-board.md`
   Deps: 2
   Traps: no emojis. The guide is part of the public Jekyll site; keep its heading
   style. Do not change any `inputSchema`.
   Skills: none

## Post-merge

1. Lead: promote `dev` to `main` (only `main` deploys) and follow the
   `cfactory-deploy-runbook` skill.
2. Lead: on a test card, call `cfactory_code_card` against the deployed MCP and
   confirm `dispatch_receipt` holds one `dispatched` item; stop it with
   `cfactory_stop_card_stage` from that item (O7).
3. Lead: tell RFactory #22 the field names: `dispatch_receipt[]` with `stage`,
   `run_id`, `revision`, `repository_id`, `status`.

## Tests

- `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_card_stage_actions.py tests/test_mcp_board_tools.py tests/test_mcp.py tests/test_board_parity.py tests/test_cards_api.py`: all pass.
- `PYTHONPATH=apps/backend $PY/pytest -q`: the whole suite passes (the required `Backend pytest` gate).
- `PATH=$PY:$PATH python scripts/ratchet_lint.py --base origin/dev --package apps/backend/cfactory --package scripts` and the same with `--tool mypy`: no changed file regressed.
- `$PY/ruff format --check --config ruff.toml apps/backend/cfactory scripts`: clean.

## Rollback

Revert the PR. Nothing is stored and no schema changes, so there is no data to
undo. A consumer that already reads `dispatch_receipt` sees the key disappear and
must treat that as "no receipt".

## Deviations

- Step 2: the manager added an early raise to `card_ops._finish_stage_action`
  after Codex handed the step back, so a refusal with no receipt skips the card
  re-read and behaves exactly as before, as the step requires. Codex's version
  re-read the card on every refusal.
- Step 3: the guide's existing sentence that an MCP card reply is byte-identical
  to the REST one (`docs/guides/planning-board.md:247-249`) was corrected, since
  the MCP card writes now add `dispatch_receipt`. Same file, not named in the
  step text.
- Tests: the ratchet CLI gates committed changes only, so before the commit the
  per-file ruff and `mypy --strict` counts were compared by hand against a copy
  of the pre-step sources. The lead should run the CLI once the code is committed.
- Tests: the whole suite was run with `--ignore=tests/test_card_lifecycle_model.py`,
  because the venv of the main checkout lacks `factory_cli`. Two tests in
  `tests/test_ratchet_foreign_errors.py` fail in that venv on the untouched main
  checkout too. CI's `Backend pytest` is the gate for both.

## Evidence

Run by the manager in the worktree, `PY=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin`.

- 1: `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_card_stage_actions.py` → 74 passed (after step 1, by Codex)
- 1 red: `PYTHONPATH=<copy of HEAD apps/backend> $PY/pytest -q tests/test_dispatch_receipt.py -k same_queued_attempt` → 1 failed, `assert True is False` (the second caller reported `dispatched: True`)
- 2: `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_card_stage_actions.py tests/test_mcp_board_tools.py tests/test_board_parity.py tests/test_cards_api.py tests/test_investigation_guards.py` → 212 passed (Codex's run; all six files pass again in the whole-suite run below)
- 2 red: `PYTHONPATH=<copy of the pre-step-2 apps/backend> $PY/pytest -q tests/test_dispatch_receipt.py -k replaced_before_reply` → 2 failed, `KeyError: 'dispatch_receipt'` on MCP and REST
- 3: `PYTHONPATH=apps/backend $PY/pytest -q tests/test_dispatch_receipt.py tests/test_mcp.py tests/test_mcp_board_tools.py` → 105 passed (Codex's run); `grep -c dispatch_receipt docs/guides/planning-board.md` → 4
- O1: `PYTHONPATH=apps/backend $PY/pytest -q --ignore=tests/test_card_lifecycle_model.py` → 2142 passed, 1 skipped, 2 failed (both in tests/test_ratchet_foreign_errors.py, which fail the same way on the untouched main checkout)
- O2: tests/test_dispatch_receipt.py (the two red tests above pass after the steps, in the same whole-suite run)
- O3: tests/test_dispatch_receipt.py
- O4: tests/test_dispatch_receipt.py
- O5: tests/test_dispatch_receipt.py
- O6: tests/test_dispatch_receipt.py
- Lint: ruff per-file counts 0 before and after on the five backend files; `mypy --strict` counts unchanged (cards.py 1, mcp.py 2, the others 0); `$PY/ruff format --check --config ruff.toml apps/backend/cfactory scripts` → 81 files already formatted

## Review triage

- codex-plan r1: 5 findings
- codex-plan r1 F1 [blocker] step 2 could return run identities without the final visibility check (refusal raised before the re-read; a vanished card skipped it) => fixed (spec D5, plan Visibility paragraph and step 2 with `test_receipt_withheld_*`; step 2 regraded heavy)
- codex-plan r1 F2 [blocker] O5 promised that an unchanged item stops the attempt, but the stop tool needs `card_key` and `expected_revision` and may answer `stop_accepted` or `upstream_stop_unsupported` => fixed (O5 reworded to exact addressing with the argument mapping in intent, spec and plan)
- codex-plan r1 F3 the refusal scope was inconsistent: investigation refusals bypass `StageRefusedError`, and the shared MCP mapper also serves `cfactory_get_card_stage_run` => fixed (the key is added to a refusal only when non-null; spec D7, plan Refusals paragraph and step 2)
- codex-plan r1 F4 the no-project refusal fixture needs the plan stage done so code runs first, and a grep count can pass with one tool description missing => fixed (step 1 fixture text; O6 and step 3 use a per-tool test)
- codex-plan r1 F5 the #668 plan's sync caveat lacked the status qualifier => fixed (plan/2026-12-23-668-create-card-description.md Design)
- agy-diff r1: 0 findings

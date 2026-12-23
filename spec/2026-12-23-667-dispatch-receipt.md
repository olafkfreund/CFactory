---
status: approved
issue: 667
intent: intent/2026-12-23-667-dispatch-receipt.md
---

# Spec: dispatch receipt (CFactory#667)

## Design

### D1. The reply key

One key, the same on every surface: top-level `dispatch_receipt`.

- `null`: this call started and queued nothing (a refusal with nothing queued, an
  "already dispatched" or "already complete" no-op, a failed dispatch, a
  superseded write, or a card write that was not an intake event).
- otherwise a non-empty list, in sequence order (plan, code, test), of

  ```json
  {"stage": "code", "run_id": "<uuid>", "revision": 1,
   "repository_id": null, "status": "dispatched"}
  ```

  `status` is `dispatched` or `queued`. `repository_id` is the integer or `null`
  recorded on the attempt. `revision` is the revision this call wrote.

The five values of an item plus the card key are the arguments of
`cfactory_stop_card_stage` (`revision` goes in as `expected_revision`). The names
`run_id` and `revision` are the ones the issue asks for and the ones
`stage_runs` already uses.

### D2. Where a receipt comes from

Only from the card that the call's own locked write returned, and only for the
stage entries that write applied.

- `card_intake._write_runs` (`card_intake.py:584-628`) gets a keyword
  `applied_names: list[str] | None = None` (the closure already has a local
  boolean called `applied`). Its `mutate` closure clears the list and fills it
  with the stage names it merged: only the merged ones when some updates were
  dropped, and none when it returns `None` (nothing written). `CardStore.update_stage_runs`
  (`cards.py:1207-1242`) already returns the row as stored inside the same
  transaction, under the card lock, so an applied entry read from that card is
  what this call wrote.
- A small helper builds the items from that card for the applied names: an entry
  counts when its `status` is `dispatched` or `queued`, its `run_id` is a string
  and its `revision` is an int. Nothing is synthesized for an entry without them.
- Nothing downstream may rebuild a receipt from `store.get`.

### D3. `_send` (`card_intake.py:677-784`)

- Success path: pass `applied_names` to the `DISPATCHED` write. When the stage is
  not in it, return the existing "superseded: the stage changed while it was being
  dispatched" result (`dispatched: false`, `ok: false`). This closes the case the
  current check misses: two callers dispatch the same queued attempt, the loser's
  write is dropped as stale, the returned card shows the winner's `DISPATCHED`
  entry with the same `run_id`, and the loser reports `dispatched: true`. The
  existing `run_id` and status check stays.
- When applied: add `receipt: [item]` to the result.
- Failure, stop-in-flight and superseded results carry no `receipt`.

### D4. `start_sequence` (`card_intake.py:933-1010`)

- Pass `applied_names` to the all-or-nothing queue write and build the queued
  items from the card it returned.
- After `dispatch_stage(todo[0])`, the result's `receipt` is, per stage of `todo`:
  the `_send` item when `_send` produced one; otherwise the queued item, except
  that the first stage's queued item is kept only when the result is a refusal
  (`refused` set: nothing was sent and the entry is still queued). When the first
  stage failed or was superseded its entry is no longer this call's queued
  attempt, so it is left out; the later stages stay in.
- The early refusals before the queue write (no tier, a live stage, a stop in
  flight) and the "every stage already completed" no-op carry no `receipt`.

### D5. `card_ops` (`card_ops.py:109-121, 161-183, 884-901`)

- `_finish_stage_action` pops `receipt` off the result, then reads the card
  again and runs the viewer-role check BEFORE it decides what to return. A
  non-null receipt leaves only after that check passed; when the card is gone the
  receipt is `null`. Today the refusal branch raises before any re-read
  (`card_ops.py:894-896`) and a vanished card skips the check
  (`card_ops.py:898-900`); both would otherwise hand run identities to a caller
  whose access changed between the queue write and the reply.
- A refusal raises `StageRefusedError(code, message, dispatch_receipt=<list or
  None>)`; the class gets that optional third field. Otherwise the reply is
  `{"stage": result, "card": ..., "dispatch_receipt": <list or None>}`. The
  receipt never comes from the re-read card.
- `_intake` attaches the `receipt` of `maybe_dispatch`'s result to the card it
  returns, through a non-persisted attribute.
- In `create_card` and `update_card` the existing `_require_card_role(result,
  access, "viewer")` already runs on the post-intake card before the return.

### D6. `Card` (`cards.py:412-416`)

`Card` gets a private attribute beside `_issue_intent`:
`_dispatch_receipt: list[dict[str, Any]] | None = PrivateAttr(default=None)`, a
read-only `dispatch_receipt` property and a `with_dispatch_receipt(receipt)`
method that returns the card with it set. It is not a model field: it is not
stored, not dumped, not in the hub `Card` schema, and every card read has it
`None`.

### D7. Transports

- `mcp.py` `_tool_create_card` and `_tool_update_card` (`mcp.py:1592-1620`) reply
  `{**card.model_dump(mode="json"), "dispatch_receipt": card.dispatch_receipt}`.
  `_tool_update_card` backs update, move and reprioritise, so all three carry it.
- The stage tools return the `card_ops` dict unchanged, so they carry it with no
  edit; so do the REST stage routes.
- A stage refusal keeps its shape, `{"error", "reason"}` over MCP
  (`mcp.py:2010`) and `{"reason", "message"}` in the REST 409 detail
  (`routes_cards.py:116-120`), and gains `dispatch_receipt` only when it is
  non-null: a run refused after its queue write. The MCP mapper is shared with
  `cfactory_get_card_stage_run` (`card_ops.py:1052`) and the investigation-card
  refusals do not go through `StageRefusedError` at all
  (`routes_cards.py:112`, `tests/test_investigation_guards.py:190`), so an
  always-present key would change unrelated replies. On an error reply an absent
  key means no receipt.
- REST `POST` and `PATCH /api/cards` keep `Card` as their response.
- The tool descriptions of the seven tools name the key in one sentence each, and
  `docs/guides/planning-board.md` gets a "Dispatch receipt" section: the shape,
  the `null` case, the stop call, and that a stale `revision` is refused with
  `revision_mismatch` (read the attempt again with `cfactory_get_card_stage_run`).

### Suggestions taken

Codex and agy both recommended the flat list and leaving a failed dispatch out.
From Codex: the same-queued-attempt race (D3) and carrying queued items through a
refusal (D4, D5). From agy: the private attribute on `Card` (D6), queued items
surviving a failed first stage (D4), and testing plan and test stage tools too.

## Alternatives rejected

- Read the identity from the re-read card: that is the bug.
- A public `dispatch_receipt` field on `Card`: it would be `null` on every read,
  change the hub contract and the cockpit type.
- One object with a `queued` array: callers would branch on two shapes; a list
  item goes straight into the stop tool.
- A second return value from `create_card` and `update_card`, with a new REST
  write model (Codex): it changes every caller and two REST response models for
  a consumer that uses MCP. It can follow if a REST consumer appears.
- Include a failed dispatch: the stop tool answers `already_terminal` for it, so
  a receipt would read as "started" and could not be acted on.
- Refuse before queueing in `start_sequence`: a behaviour change outside the ask.

## Risks

- The loser of a same-attempt race now gets `dispatched: false` with the
  superseded reason, and its audit entry is `ok: false`. That is the truthful
  answer, and it is the only changed behaviour for existing callers.
- A superseded or losing call may still have started an upstream task that no
  record points at. That gap exists today; the receipt is `null` there and the
  guide says so. Not fixed here.
- A receipt's `revision` goes stale when the attempt changes (a queued stage is
  dispatched, a completion settles it). The stop tool then refuses with
  `revision_mismatch`, which is safe; the guide says to read the attempt again.
- RFactory's current reply parsing reads `stage.ok`, `stage.dispatched`,
  `card_key` and `stage_runs` only, so the new key does not break it.
- `card_intake.py`, `card_ops.py`, `cards.py`, `mcp.py` and `routes_cards.py`
  are under the per-file ratchet; a new violation in any fails CI.

## Verification

- O1: `tests/test_dispatch_receipt.py`: each stage tool and its REST twin replies
  the key; `null` on a no-op and on a refusal with nothing queued; the item has
  exactly the five keys.
- O2: red test 1 (fails on a73242b): two `dispatch_stage` calls from the same
  queued snapshot; the second must return `dispatched: false` and no receipt (assert the loser
  first, so a missing winner receipt cannot mask the race); plus a mixed
  stale-and-fresh `_write_runs` call in both `all_or_nothing` modes. Red
  test 2 (fails on a73242b): another attempt is installed between the locked
  write and the reply; the receipt names the first attempt while `card.stage_runs`
  shows the second.
- O3: run on a `hard` card lists plan `dispatched` and code and test `queued`; a
  failing first stage still lists the queued later stages; a run refused after
  the queue write carries the queued items in the refusal. The refusal fixture
  has the plan stage already `done` and no intake project, so code is the first
  stage owed and `no_intake_project` refuses it (`card_intake.py:460, 967`).
- O4: MCP create, update and move to `ready` with a tier reply a one-item list; a
  backlog write replies `null`; `GET /api/cards/{key}` has no such key.
- O5: with the mapping of D1, a `queued` code item answers `stopped` and a
  `dispatched` code item `stopped` or `stop_accepted` from
  `cfactory_stop_card_stage`; an item of an earlier attempt leaves a later
  attempt on the same stage untouched. A dispatched plan item is addressed too,
  and the stop tool's own `upstream_stop_unsupported` answer is not this
  feature's to change.
- O6: a test asserts `dispatch_receipt` in the description of each of the seven
  tools by name; the guide's stop example is read in review.
- O7: after the promotion to `main` and the deploy, the lead calls
  `cfactory_code_card` on a test card and reads `dispatch_receipt`.

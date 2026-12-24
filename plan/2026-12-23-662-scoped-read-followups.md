---
status: draft
issue: 662
spec: spec/2026-12-23-662-scoped-read-followups.md
tiers:
  1: "heavy - concurrency: closes a race between a card edit and event write-back"
  2: "standard - which tools run in the thread pool, with a regression test"
  3: "light - one guide paragraph"
  4: "light - records the card model evidence, with an existing CI check"
reviewers:
  - agy (plan) # second provider on a heavy concurrency change
  - agy (diff) # independent check of the race handling
files:
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/mcp.py
  - docs/guides/planning-board.md
  - tests/test_scoped_reads.py
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-23-662-scoped-read-followups.md
  - spec/2026-12-23-662-scoped-read-followups.md
  - plan/2026-12-23-662-scoped-read-followups.md
dependencies: []
---

# Plan: finish the scoped-read follow-ups (CFactory#662)

A completion event must not write to a card that was re-keyed after it was read,
and MCP roll-ups and anomalies must not block the event loop. The third point of
the issue, an MCP test for a scoped read, is already in
`tests/test_scoped_reads.py` (`_mcp` posts to `/mcp`), so nothing is added for it.

Base branch `dev`. A trial of steps 1 to 3 was built on it.

Decisions (Decided by the manager on the owner's pre-approval of 2026-12-23):

- The key check is an optional argument of `update_stage_runs`, checked under
  the row lock. No snapshot compare and no second card selection.
- Only roll-ups and anomalies move to the thread pool.
- Point 3 is dropped as already covered.
- A send already under way is still recorded, but no longer restores the old key
  (spec, Design).
- No new table, setting, route or OpenAPI change. The repo has no changelog, so
  the guide carries the note.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a re-keyed card is not written by the old key's event | `test_a_card_re_keyed_during_write_back_is_left_alone`, `test_a_re_keyed_card_gets_no_next_stage` | pre-merge |
| O1 a re-key during a send is kept | `test_a_re_key_during_the_send_is_not_undone` | pre-merge |
| O2 roll-ups and anomalies run off the event loop | `test_aggregate_tools_run_off_the_event_loop` | pre-merge |

## Steps

1. `cards.py` `update_stage_runs`: add `correlation_key: str | None = None`;
   after the lock and re-read, return the card unwritten when its key differs.
   `card_intake.py`: `_settle` takes and passes `correlation_key` (add
   `# noqa: PLR0913`); `apply_status` passes `item.correlation_key`, returns
   `None` when the settled card holds another key, and passes it to the final
   status write; `_advance` writes `blocked` through `update_stage_runs` with
   `card.correlation_key`; `_claim` passes `card.correlation_key` when
   `advancing`, else no key; `dispatch_stage` sets `correlation_key` on the card
   only when the claimed card had none. Add the three re-key tests named under
   "Done when" to `tests/test_scoped_reads.py`.
   → verify by `pytest -q -o "pythonpath=apps/backend tests" tests/test_scoped_reads.py`
   Deps: none
   Traps: `mutate` must not call the store. `_settle` is also used by the poll,
   which passes no key.
   Skills: none

2. `mcp.py`: add `_THREADED_NAMES` (investigation and notes names plus
   `cfactory_get_rollups` and `cfactory_get_anomalies`) and use it in
   `mcp_endpoint`. Add the off-the-loop test.
   → verify by the same command
   Deps: none
   Traps: none
   Skills: none

3. `docs/guides/planning-board.md`, "Status write-back", before "When the
   completion event is lost": the card must still hold the event's key when it
   is written.
   → verify by reading the diff
   Deps: 1
   Traps: none
   Skills: none

4. Refresh the card model evidence. The manager runs this after the code commit
   (and after any later rebase):
   `factory verify run model-cfactory-card-lifecycle --note 'event write-back
   checks the card key under the lock (CFactory#662); no lifecycle rule
   changed'`, then commit `verify/ledger.tsv` and `verify/history.tsv`. Setup is
   in `docs/guides/planning-board.md`, "Updating the evidence". If the model does
   not hold, stop and return to the spec.
   → verify by `pytest -q -o "pythonpath=apps/backend tests" tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: `history.tsv` is append-only. Uncommitted covered files are refused.
   Skills: none

## Tests

- `pytest -q -o "pythonpath=apps/backend tests" tests/test_scoped_reads.py`: all
  pass. On the old code the eight new cases fail.
- The whole suite: passes after step 4. Before it, the model evidence tests fail
  as stale. `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on
  plain dev on the planning host.
- `ruff check` and `ruff format --check` on the changed Python files: clean.
- `mypy --strict` on the three changed backend files: no new errors against dev
  (the code-quality CI ratchet runs it on changed files).

## Rollback

Revert the merge. No data or schema change.

## Deviations

None yet.

## Evidence

## Review triage

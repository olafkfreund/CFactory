---
status: approved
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

Base branch `dev`. CFactory#669 and CFactory#676 merge first. Both edit
`_send`, `_claim` or `start_sequence` in `card_intake.py`. The trial of steps 1
to 3 was made on commit `54ae84031e39143ed4b62181d11917e5a69dd56e` (branch
`fix/669-orphan-tasks`, built on dev `a20eea5`) with the CFactory#676 trial patch
on top (sha256 `1014bbc8ede2...`). That patch does not apply as it is. Two hunks
in `_send` were merged by hand: keep #669's checked `project` value and add
#676's agent `note` as the record's `detail`. Rebase on the merged dev before
step 1.

Decisions (Decided by the manager on the owner's pre-approval of 2026-12-23):

- The key check is an optional argument of `update_stage_runs`, checked under
  the row lock. No snapshot compare and no second card selection.
- A send sets `correlation_key` only when the row has none. This is checked
  under the row lock in `update_stage_runs`, not from the card that was claimed.
  So a key set by hand during a first send is kept.
- The answer and the audit record of a send use the key the card has after the
  write. A failed or superseded send answers with no key, as before.
- `_advance`'s `blocked` write and the final status write have separate tests.
- A send already under way is still recorded.
- Only roll-ups and anomalies move to the thread pool.
- Point 3 is dropped as already covered.
- No new table, setting, route or OpenAPI change. The repo has no changelog, so
  the guide carries the note.

Known limit, not part of this issue: a write can hit another tenant's card with
the same `card_key`. It is filed as CFactory#684.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a re-keyed card is not written by the old key's event, and a send keeps the new key | every test with `re_key` or `key_set` in its name (step 1) | pre-merge |
| O2 roll-ups and anomalies run off the event loop | `test_aggregate_tools_run_off_the_event_loop` | pre-merge |

## Steps

1. Tests first, in `tests/test_scoped_reads.py`:
   - `test_a_card_re_keyed_before_the_settle_is_left_alone`
   - `test_a_re_keyed_card_gets_no_final_status` (a card with nothing to settle
     or advance)
   - `test_a_re_keyed_card_is_not_blocked_for_a_failed_stage` (calls `_advance`
     alone with a card read before the re-key)
   - `test_a_re_key_stops_a_sequence_with_nothing_to_settle`
   - `test_a_re_keyed_card_gets_no_next_stage` (three seams)
   - `test_a_re_key_during_the_send_is_not_undone` (keyed card; checks answer
     and audit)
   - `test_a_key_set_by_hand_during_a_first_send_is_kept` (card with no key;
     checks answer and audit)

   Then `cards.py` `update_stage_runs`: add `correlation_key: str | None = None`.
   After the lock and re-read, return the card unwritten when its key differs. In
   the field loop, skip `correlation_key` when the row already has one.
   `card_intake.py`:
   - `_settle` takes and passes `correlation_key` (add `# noqa: PLR0913`).
   - `apply_status` passes `item.correlation_key`, returns `None` when the
     settled card holds another key, and passes the key to the final status
     write.
   - `_advance` writes `blocked` through `update_stage_runs` with
     `card.correlation_key`.
   - `_claim` passes `card.correlation_key` when `advancing`, else no key.
   - `_send` answers with `written.correlation_key`. Its write stays as it is.
   red: `pytest -q -o "pythonpath=apps/backend tests" tests/test_scoped_reads.py -k "re_key or key_set"`
   (nine cases fail on the old code)
   → verify by the same command: all pass
   Deps: none
   Traps: `mutate` must not call the store. `_settle` is also used by the poll,
   which passes no key.
   Skills: none

2. `mcp.py`: add `_THREADED_NAMES` (investigation and notes names plus
   `cfactory_get_rollups` and `cfactory_get_anomalies`) and use it in
   `mcp_endpoint`. Add `test_aggregate_tools_run_off_the_event_loop` (two
   cases).
   → verify by `pytest -q -o "pythonpath=apps/backend tests" tests/test_scoped_reads.py`
   Deps: none
   Traps: none
   Skills: none

3. `docs/guides/planning-board.md`, "Status write-back", before "When the
   completion event is lost": the card must still hold the event's key when it
   is written, and a stage already being sent keeps the new key.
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

- `tests/test_scoped_reads.py`: 54 pass. With its new tests on the old code,
  eleven cases fail and 43 pass.
- Each guard was removed alone on a copy of the trial, and at least one new test
  failed each time: the settle key, the stop in `apply_status`, the key in
  `_advance`, `_claim` and the final write, the check under the lock, the
  set-only-when-empty skip, the answered key, and each of the two thread pool
  names.
- Trial run of the 44 test files that use the changed code: the only failures
  that stay are three card model gate tests (red until step 4) and
  `test_run_refuses_cfactory_from_outside_the_snapshot`, which also fails on
  plain dev on the planning host.
  `test_notes_publication_runs_in_threadpool` failed once under four parallel
  runs and passed when its file ran alone.
- `ruff format --check` on the changed Python files: clean.
- `ruff check`: one error, `PLR0915` on `_send`. The merged #669 and #676 base
  already has it, and this work adds no statement to `_send`.
- `mypy --strict` on the three changed backend files: the same errors before and
  after on the trial base, so none is new.

## Rollback

Revert the merge. No data or schema change.

## Deviations

- Step 1: built on dev with #669 and #676 merged. The `PLR0915` finding named
  under Tests is gone, because #676 moved the agent handling out of `_send`.

## Evidence

- 1 red: `pytest tests/test_scoped_reads.py` on dev without this change → 11 failed, 43 passed
- 1: `pytest tests/test_scoped_reads.py tests/test_card_stage_agent.py tests/test_orphaned_dispatch.py tests/test_card_stage_actions.py tests/test_card_poll_settle.py` → 244 passed
- 2: apps/backend/cfactory/mcp.py
- 3: docs/guides/planning-board.md
- 4: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_scoped_reads.py -k "re_key or key_set"` → all passed
- O2: `pytest tests/test_scoped_reads.py -k test_aggregate_tools_run_off_the_event_loop` → all passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] A key set during a first send on a card without a key is still overwritten => fixed (735a640a95)
- agy-plan r1 F2 No separate tests for the blocked write and the final status write => fixed (735a640a95)
- agy-plan r1 F3 Two O1 rows in the Done when table => fixed (735a640a95)
- agy-plan r1 F4 After a re-key during a send the answer and the audit record name the old key => fixed (735a640a95)
- agy-plan r2: 0 findings
- agy-diff r1: 0 findings

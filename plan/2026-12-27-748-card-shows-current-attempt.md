---
status: draft
issue: 748
spec: spec/2026-12-27-748-card-shows-current-attempt.md
tiers:
  1: "heavy — decides which card may see which run (repository and tenant separation)"
  2: "heavy — the same decision on the public reads and the repository totals"
  3: "light — one guide section"
reviewers:
  - codex (plan) # heavy: a wrong join shows one repository's run to another
  - agy (diff)   # did not write it
files:
  - apps/backend/cfactory/card_scope.py
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/mcp.py
  - tests/test_card_current_attempt.py
  - docs/guides/planning-board.md
  - intent/2026-12-27-748-card-shows-current-attempt.md
  - spec/2026-12-27-748-card-shows-current-attempt.md
  - plan/2026-12-27-748-card-shows-current-attempt.md
dependencies: []
---

# Plan: read each stage's results by the run that produced them

CFactory, branch `fix/748-key-follows-attempt` off `dev`. The PR says `Refs #748`: two outcomes are proven after the release.
All steps are done by the manager, in order.

## Decisions (from the approved spec)

1. `correlation_key` keeps its meaning and stays write-once. Only reads change. No migration, no change to status writes.
2. **Rows of a card:** its `correlation_key`, each stage run's `ref` (current and `history`), and `pf-<session>` for plan runs.
   Read in one query through the tenant-scoped store.
3. **Today's path stays** when the card's key is the only one of those rows that exists and every recorded run has that key as
   its `ref` or has no `ref`. The answer is then `scoped_item`'s, unchanged.
4. **A stage's state** comes from the row whose slice names the current run (`upstream_id` or `listed_id`; for TFactory the
   project must not contradict `upstream_project`, as in `card_intake._other_task`). Two such rows: the later `updated_at`.
   - a current run that was sent and has no such row: an empty slice;
   - a stage with no recorded run: the slice `scoped_item` gives for the key's row, as today.
5. **Polled rows have a slice and no events** (production: FCT-171's second build). So a whole slice is shown when no other card
   in another or unverifiable repository, or in another tenant, recorded the same run. Otherwise only what the card's owned events
   rebuild (`_rebuilt_slice`).
6. **Other claimants of a run** are found by the run's ids in every card's `stage_runs`, `history` and deleted cards included
   (`CardStore.stage_run_cards`), because they need not share the key. Cards that carry the row's key count too, as today.
7. **Timeline:** the owned events of all rows, each once (by event id), in time order. `attempts()` reads them as today, and also
   lists an earlier run that has only a polled slice.
8. **Repository totals** stay one view per stored row. The rows are those of decision 2 for the repository's cards, each row once.
9. `filtered` is true when the view was composed or filtered.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a stage sent again shows the new run | tests with the stored shapes of FCT-171 and FCT-173; then a disposable card planned, stopped and planned again | pre-merge |
| O2 a planned and then built card shows both | tests with a build under `af-<task>` and under `<repo>#<n>` | pre-merge |
| O3 the stopped run is listed and decides nothing | tests: two attempts, a late event of the old run | pre-merge |
| O4 no card shows another's run | the separation tests, each failing when its safeguard is removed | pre-merge |
| O5 production shows O1 and O2 | two disposable cards after the release | post-merge |

## Steps

1. `card_scope.py`: `result_keys(card)` and `card_item(cards, items, card)`; `store.py`: `get_many(keys)`, built on `_picked`
   and `_sees` like `reports`. Tests first, in `tests/test_card_current_attempt.py`: both production shapes, before and after
   the new run reports; plan then build, both keys; discarded plan under `pf-`; polled slice without events; late event of the old
   run; the same key in two repositories; the same run id recorded by a card in another repository under another key; two tenants;
   a deleted claimant; one TFactory id in two projects; an unverifiable repository; a card with one run (equal to `scoped_item`).
   → verify by `just test tests/test_card_current_attempt.py tests/test_scoped_reads.py`
   Deps: none
   Traps: `card_scope` must not import `card_intake` or `mcp`; `stage_run_cards` ignores the tenant scope, so use it only to
   refuse, never to show; the ruff and `mypy --strict` ratchet covers every changed file
   Skills: none
2. `mcp.py`: `_scoped_card_item` uses `card_item`, and every miss still answers with the same error; `_repository_views` walks the
   rows of decision 8. Tests: work item, timeline, rollups and anomalies through the tool door; totals with two cards on one key,
   and with one card on two rows; the miss answer is identical for each kind of miss. Measure one read and one repository total on
   a copy of production's database, before and after.
   → verify by the full backend suite, `ruff` and `mypy --strict` on the changed files
   Deps: 1
   Traps: no card key or run id of another repository in any error or log
   Skills: none
3. `docs/guides/planning-board.md`, the section on repository-scoped reads: which runs a card shows. → verify by reading
   Deps: 2
   Traps: none
   Skills: none

## Post-merge

1. Release `dev` to `main` (this deploys to production): back up the database, announce on the agent bus, merge, check health.
2. O5: plan, stop and plan a disposable card again, and read its attempts. Plan and then build a second one, stop the build once
   it reports, and read both stages. Delete the cards and close their issues.

## Tests

`just test` passes. For O4, remove each safeguard in turn (tenant scope, claimants by run id, project check, deleted claimants) and
show that a test fails.

## Rollback

Revert the merge and release again. Nothing stored changes, so the previous image also works.

## Deviations

None yet.

## Evidence

## Review triage

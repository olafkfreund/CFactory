---
status: approved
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
   `owns_event`, `scoped_item` and `attempts` keep their behaviour: the write-back uses them too.
2. **Rows of a card:** under its `correlation_key`; under each recorded run's `ref` (current and `history`); `pf-<session>` for plan
   runs; and rows whose stage slice or stored events name a recorded `upstream_id` or `listed_id`. Tenant-scoped and visible rows only.
3. **Today's path** (`scoped_item`, unchanged answer) only when each stage has at most one recorded run, no row but the key's own
   holds results, and no foreign claimant recorded any run the row holds, in a slice
   or an event, stages this card never sent included. The same-repository limit of #583 stays.
4. **Current report of a stage:** the row whose slice or events name the current run; a run without ids matches by `ref`; for a
   `reran` test only a report since `dispatched_at` (the rule of `card_intake._reported_since`); a TFactory project that contradicts
   `upstream_project`, or a blank one on a row where the run has a project, does not match. Two rows: a finished report before an
   unfinished one, then the newest matching event, then the later row. `updated_at` alone is not used: a heartbeat for another
   stage changes it (`store.py:741-748`).
5. **Shown:** `task_id`, `status`, `phase`, from the slice only when the slice itself names the run, otherwise from the run's newest
   scalar event. Everything else (`usage`, `workers`, `rollups`, `extra`) comes from events
   naming the run (`_rebuilt_slice`), because `upsert` keeps the poll-blind fields of an earlier task (`store.py:816-830`).
   No match for a sent run: an empty slice. A stage with no recorded run: `scoped_item`'s slice of the key's row.
6. **Foreign claimant:** a card in another or unverifiable repository, or another tenant, that recorded the same run id (service,
   id, and project for TFactory) under any key, `history` and deleted cards included (`CardStore.stage_run_cards`), or that carries
   the row's key and matches the event, as today. The run is then shown to neither.
7. **Timeline and attempts** are computed together from the selected rows and the recorded runs, before the view is reduced.
   Events with an id appear once; events without an id are all kept. A polled run without events is listed from its slice.
8. **Repository totals:** the rows of decision 2 for the repository's cards. A run held by two rows counts once, from the row
   decision 4 picks.
9. `filtered` is true whenever today's path was not taken.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a stage sent again shows the new run | tests with the stored shapes of FCT-171 and FCT-173 | pre-merge |
| O2 a planned and then built card shows both | tests with one dispatch record and the result stored under `af-<task>`, then under `<repo>#<n>` | pre-merge |
| O3 the stopped run is listed and decides nothing | tests: two attempts, a late event of the old run | pre-merge |
| O4 no card shows a run of another repository or tenant | the separation tests, each failing when its safeguard is removed | pre-merge |
| O1, O2 on production | two disposable cards after the release | post-merge |

## Steps

1. `card_scope.py`: the rows, the claimants and the composed view with its attempts; `store.py`: one read returning the visible rows
   for a set of keys and run ids. Tests first, in `tests/test_card_current_attempt.py`:
   - both production shapes, before and after the new run reports; a discarded plan under `pf-`; a late event of the old run;
   - one dispatch record, the result under `af-<task>`, then moved to `<repo>#<n>` with the first row deleted;
   - a row written by one task's events and then polled for another: no usage or workers of the first;
   - a Recover with the same id and project, before and after its first report;
   - a contradicting project, and a blank one, each with a single claimant;
   - the same run recorded by another repository's card under another key, on a card that would otherwise take today's path;
   - a row under the card's key that also holds a run recorded by another repository's card under another key;
   - a late event of the stopped run that replaced the slice after the new run reported;
   - a row under another key whose slice was replaced, so only an event still names the run;
   - one run on two rows, with a heartbeat for another stage on the older one;
   - the same key in two repositories; two tenants; a deleted claimant; an unverifiable repository;
   - a plan recorded by `ref` only, then a build; two events without ids; an earlier run known only from polling;
   - a card with one run equals `scoped_item`; two cards of one repository on one key behave as today.
   → verify by `just test tests/test_card_current_attempt.py tests/test_scoped_reads.py`
   Deps: none
   Traps: `card_scope` must not import `card_intake` or `mcp`; `stage_run_cards` ignores the tenant scope, so use it only to
   refuse, never to show; the ruff and `mypy --strict` ratchet covers every changed file
   Skills: none
2. `mcp.py`: `_scoped_card_item` uses `card_item`, and every miss still answers with the same error; `_repository_views` walks the
   rows of decision 8. Tests: work item, timeline, rollups and anomalies through the tool door; totals with two cards on one key,
   with two different runs on two rows, and with one run on two rows (its token use counted once); the miss answer is identical for each kind of miss. Measure one read and one repository total on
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
2. O1 and O2 live: plan, stop and plan a disposable card again, and read its attempts. Plan and then build a second one, stop the build once
   it reports, and read both stages. Delete the cards and close their issues.

## Tests

`just test` passes. For O4, remove each safeguard in turn (tenant scope, claimants by run id, project check, deleted claimants, report since the re-run) and
show that a test fails.

## Rollback

Revert the merge and release again. Nothing stored changes, so the previous image also works.

## Deviations

- Steps 1 to 3 are one commit: the tests read through the MCP tools, so steps 1 and 2 are proven together.
- Decision 3 is stricter: a row that names the card's run in a contradicting TFactory project, and a card whose only recorded
  run is an earlier one, are also composed instead of taking today's path.

## Evidence

- 1: f0e7637
- 1 red: `pytest tests/test_card_current_attempt.py on the code before the change` → 25 failed, 1 passed (the unchanged answer)
- 1: `the same tests with each of 12 safeguards removed in turn` → at least one test fails each time
- 2: f0e7637
- 2 red: `pytest tests/test_card_current_attempt.py -k "totals or anomalies" on the code before the change` → 2 failed
- 2: `the full backend suite in 40 parts` → all pass, except tests/test_card_lifecycle_model.py, which needs factory_cli and runs in CI
- 2: `one read and one repository total on a copy of production (54 cards)` → 0.3 to 3.2 ms and 1.6 to 31 ms
- 3: docs/guides/planning-board.md
- O1: `FCT-171 and FCT-173 read from a copy of production, before and after` → nothing shown; then the current run and both attempts
- O2: tests/test_card_current_attempt.py
- O3: tests/test_card_current_attempt.py
- O4: tests/test_card_current_attempt.py

## Review triage

- codex-plan r1: 9 findings
- codex-plan r1 F1 [blocker] today's path skips a claim under another key => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 3; the same-repository part is the owner's #583 decision and stays)
- codex-plan r1 F2 [blocker] a polled slice can carry another task's token use => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 5)
- codex-plan r1 F3 a build moved to another key is lost => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 2)
- codex-plan r1 F4 a recovered test keeps its id => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 4)
- codex-plan r1 F5 a blank project can mean a collision => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 4)
- codex-plan r1 F6 earlier polled runs are lost after the view is reduced => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 7)
- codex-plan r1 F7 plans with only a ref, and events without ids => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decisions 4 and 7)
- codex-plan r1 F8 one row is not one run in the totals => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 8)
- codex-plan r1 F9 O1 had two gates => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, Done when)
- codex-plan r2: 4 findings
- codex-plan r2 F1 [blocker] today's path can expose another card's run in the same row => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 3)
- codex-plan r2 F2 [blocker] a late event can replace the slice => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 5)
- codex-plan r2 F3 [blocker] a run known only from an event is not found => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 2)
- codex-plan r2 F4 [blocker] a heartbeat makes an older row look newest => fixed (plan/2026-12-27-748-card-shows-current-attempt.md, decision 4)
- agy-diff r1: 5 findings
- agy-diff r1 F1 a blank project on the card's own row was shown => fixed (a47d4b2)
- agy-diff r1 F2 a send time without a zone raised an error => fixed (a47d4b2)
- agy-diff r1 F3 a worker's event brought back the old status of a re-run test => fixed (a47d4b2)
- agy-diff r1 F4 a worker's event on another row blanked the status => fixed (a47d4b2)
- agy-diff r1 F5 a stopped plan could wait for approval => fixed (a47d4b2)

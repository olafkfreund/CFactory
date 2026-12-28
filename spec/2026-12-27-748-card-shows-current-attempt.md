---
status: approved
issue: 748
intent: intent/2026-12-27-748-card-shows-current-attempt.md
---

# Spec: read each stage's results by the run that produced them

## Design

The card already records every run it sent, with that run's ids, in `stage_runs` (`ref`, `upstream_id`, `listed_id`, and up to
five earlier runs in `history`). Reads use those records. `correlation_key` keeps its meaning and stays write-once.

1. **Which work items belong to a card.** The rows under the card's `correlation_key` and under the `ref` of each recorded run,
   the row `pf-<session>` for a plan (PFactory's closing event puts a discarded session there), and any row whose stage or events
   name a recorded run's id. The last one is needed because polling can move a build from `af-<task>` to `<repo>#<n>` and delete the first
   row. All reads go through the tenant-scoped store.
2. **When nothing changes.** A card keeps today's path and today's answer when each stage has at most one recorded run, all its
   results are in the one row under its key, and no card in another or unverifiable repository or tenant recorded any run that row holds.
3. **Otherwise the view is built from the card's own runs.** For each stage:
   - **Which report is current.** The row that names the current run. A plan recorded before ids were stored is matched by its `ref`.
     TFactory's Recover gives the new run the old id, so there a report counts only when it came after the run was sent, the
     rule the status already uses. If TFactory's project contradicts the run's, or is blank because two projects hold the id, the
     report is not shown.
   - **Two rows hold the run:** a finished report wins over an unfinished one, then the newest event. A row's own time does not
     count, because a progress report for another stage changes it.
   - **What is shown of it.** Task id, status and phase, from the row's stage only when that names the run, otherwise from the
     run's own newest event. Token use, workers and other details come only from events that name the
     run, because polling keeps those fields from an earlier task in the same row.
   - **No report yet:** the stage is empty, not the stopped run's result.
4. **Earlier runs** stay in the timeline and in the attempts, taken from the recorded `history` before the view is reduced. Two
   runs with one TFactory id are listed as one attempt, as today; its state is the newest report's.
5. **Who owns a run.** A run that a card in another or unverifiable repository or tenant also recorded, under any key, deleted cards
   included, is shown to neither. Events without an id are never merged with each other.
6. **Repository totals** count each run once, also when two rows or two cards hold it.

It is used by `mcp._scoped_card_item` (work item and timeline) and `mcp._repository_views` (rollups and anomalies).

**Not changed:** how a card's status is written. Plan results already find their card by session (#704), and polling settles
builds and tests by the listed id (#673).

## Alternatives rejected

- **Move the key to the new run.** Smaller, but it fixes only case 1: a planned and then built card would still miss one of the
  two. It also drops the stopped run's results from the card, and changes a key that #662's guards rely on staying put.
- **Send the card's key to AIFactory and PFactory.** Needs changes and releases in two more services, and gives a new run the
  stopped run's key, so their results would mix in one row.
- **Merge the rows in the database.** Needs a migration and cannot be undone.

## Risks

- **Showing a run that is not the card's.** The worst outcome, so it is tested first: same key in two repositories, two tenants,
  a deleted card, and an id that repeats in two projects.
- **Less detail than today** for a card with several runs, when only polling reported token use. Showing another run's numbers
  would be worse.
- **Totals counted twice.** Covered by item 6 and a test.
- **More reading per card.** One extra query per read. The plan measures it on a copy of production's data.

Rollback: revert and release again. Nothing stored changes.

## Verification

- O1: unit tests for a plan and a build stopped and sent again, with the stored shapes of FCT-173 and FCT-171. After the
  release: plan, stop and plan a disposable card again, then read its attempts.
- O2: unit test with a plan session, then a build reported as `af-<task>` and as `<repo>#<n>`. After the release: a disposable
  card planned and then built.
- O3: unit test: two attempts listed, and a late event of the stopped run changes neither the status nor the current state.
- O4: the four separation tests above; each must fail when its own safeguard is removed.

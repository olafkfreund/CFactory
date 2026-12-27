---
status: approved
issue: 748
intent: intent/2026-12-27-748-card-shows-current-attempt.md
---

# Spec: read each stage's results by the run that produced them

## Design

The card already records every run it sent, with that run's ids, in `stage_runs` (`ref`, `upstream_id`, `listed_id`, and up to
five earlier runs in `history`). Reads use those records. `correlation_key` keeps its meaning and stays write-once.

1. **Which work items belong to a card.** A new helper in `card_scope.py` returns the keys to read: the card's
   `correlation_key`, plus the `ref` of each stage's current and earlier runs. For a plan also `pf-<session>`, where PFactory's
   closing event puts a discarded session. At most 25 keys, normally one to three, read in one query.
2. **One view per card.** `card_scope` builds the card's work item from those rows:
   - each stage's state comes from the row that holds its **current** run, matched by the run's ids, never by the key alone;
   - a current run with no report yet gives an empty stage, not the stopped run's result;
   - the timeline holds the events of the card's own runs, once each, in time order. Attempts are listed from it, as today.
3. **Who owns an event.** The existing rule `owns_event` decides for the added rows too. A run that another card in another or
   unverifiable repository also claims is shown to neither. Rows are read through the tenant-scoped store.
4. **When nothing changes.** A card whose runs all sit under its key takes today's path (`scoped_item`) and gets today's answer.
5. **Where it is used.** `mcp._scoped_card_item` (work item and timeline) and `mcp._repository_views` (rollups and anomalies).
   In the repository totals each run counts once, also when two cards share a key.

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
- **Totals counted twice.** Covered by item 5 and a test.
- **More reading per card.** One extra query per read. The plan measures it on a copy of production's data.

Rollback: revert and release again. Nothing stored changes.

## Verification

- O1: unit tests for a plan and a build stopped and sent again, with the stored shapes of FCT-173 and FCT-171. After the
  release: plan, stop and plan a disposable card again, then read its attempts.
- O2: unit test with a plan session, then a build reported as `af-<task>` and as `<repo>#<n>`. After the release: a disposable
  card planned and then built.
- O3: unit test: two attempts listed, and a late event of the stopped run changes neither the status nor the current state.
- O4: the four separation tests above; each must fail when `owns_event` or the tenant scope is removed.

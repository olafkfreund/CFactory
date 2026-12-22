---
status: approved
issue: 583
author: olafkfreund
---

# Intent: Repository-scoped work-item, timeline and anomaly reads with typed attempt detail

## Problem

RFactory (olafkfreund/RFactory#28) reviews plans, code and tests for one project. It cannot safely use CFactory's work-item reads:

- `cfactory_get_workitem` and `cfactory_get_timeline` address an item by `correlation_key` only. The key can be a bare issue number, and cards in different repositories can carry the same one. `work_items.correlation_key` is globally unique (`apps/backend/cfactory/store.py:372`), so those cards share one work item and a read returns both repositories' stages and events merged.
- `cfactory_get_rollups` and `cfactory_get_anomalies` scan every work item of every repository.
- A completion event is written back to the oldest card with a matching correlation key (`cards.py:858`), so a `stage_runs` entry can be settled by another repository's run.
- The reads return free dictionaries. A client has to guess where the branch, the PR, the test result, the plan findings and a pending approval are.
- Over MCP these four reads use the unscoped store, so they are not tenant-filtered either.

## Proposed outcome

- A caller that names `repository_id` and `card_key` gets the work item and timeline of that card only. A card in another repository, a missing card and a card with no work item give the same not-found answer.
- A caller that names `repository_id` gets anomalies and roll-ups for that repository's cards only.
- Each scoped work-item and timeline answer lists typed attempts per stage: when it was observed, branch, PR reference, tests passed and failed, failing test names, plan findings, whether a human approval is pending. A field with no stored source is null.
- A completion event settles the card whose dispatch record matches the event's task. It never settles a card in a different repository because that card is older.
- Calls that pass only `correlation_key` behave as today.

## Affected users and systems

- CFactory backend (`apps/backend/cfactory`): MCP read tools, card store, completion-event write-back.
- RFactory, the first client of the scoped reads.
- Existing MCP and REST clients: no change for them.

## Constraints

- No new table and no migration. No `run_id` (that is #584). No change to the `{correlation_key}` REST path routes (#603).
- The unscoped forms stay for compatibility; they are not made safe here.
- Nothing is invented: a typed field is filled only from data CFactory already stores or already receives on the completion event.
- When data cannot be attributed to one card, the scoped read leaves it out rather than showing another repository's data.
- No deployment, cluster or gitops change.

## Open questions

None. Owner chose approve-unseen for this wave (2026-12-05).

---
status: approved
issue: 662
author: olafkfreund
---

# Intent: finish the scoped-read follow-ups (CFactory#662)

## Problem

Checked against `origin/dev` after #661, #665 and #673.

1. Still true. `apply_status` picks the card for a completion event from an
   unlocked read, and its later writes do not look at the key again. A card
   re-keyed in between is still settled, and a failed result blocks it. A test
   reproduces this: the card goes from `backlog` to `blocked`.
2. Still true. `cfactory_get_rollups` and `cfactory_get_anomalies` run on the
   event loop. With a repository they query per card, so other requests wait.
3. Already solved, so it is not part of this work. `tests/test_scoped_reads.py`
   sends scoped reads as `POST /mcp` through the test client (`_mcp`), for
   example `test_scoped_reads_show_each_card_only_its_own_run` and
   `test_every_miss_reads_the_same`. They came in with #659 (`b41e1ce`).

## Proposed outcome

- **O1.** A completion event writes nothing to a card that no longer holds the
  event's correlation key, and starts no stage for it. A send already under way
  when the card is re-keyed is still recorded, without restoring the old key. A
  key set by hand during a card's first send is kept too.
- **O2.** The MCP roll-up and anomaly tools run off the event loop.

## Affected users and systems

The CFactory backend: completion-event write-back and the `/mcp` endpoint.

## Constraints

No new dependency, setting, table or route. Tool names and answers do not change.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23:

- Point 3 is dropped as already covered.
- Only roll-ups and anomalies move to the thread pool, as the issue names them.
- Writes that hit another tenant's card with the same `card_key` are not part of
  this issue. They are a known limit, filed as CFactory#684.

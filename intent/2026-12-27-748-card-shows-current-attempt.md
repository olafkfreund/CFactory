---
status: approved
issue: 748
author: olafkfreund
---

# Intent: a card shows the results of its own current attempt

## Problem

A card finds its results through one `correlation_key`, set by the first stage it was ever sent to and never changed. A
service reports each run under that run's own key. So a card misses results in two cases:

1. **Sent again after a stop.** FCT-173 was planned (session 425), stopped and planned again (426). Its key still names
   425. FCT-171 is the same for builds (183, then 184). Both confirmed in the production database on 2026-12-27.
2. **Planned, then built.** Found while writing this. CFactory does not send AIFactory the card's key, and AIFactory reports
   a build under `<repo>#<issue>`, its contract's key or `af-<task>` (`services/completion.py`, `correlation_key()`). The
   card's key is the plan's session. This follows from the code; no production card has been both planned and built yet.

The person sees an empty work item and no attempts while the results are stored.

## Proposed outcome

- **O1.** After a stage is stopped and sent again, the card's work item and attempts show the new run.
- **O2.** A card that was planned and then built shows both its plan and its build.
- **O3.** The stopped run stays visible as an earlier attempt, and does not decide the card's status.
- **O4.** This change never shows a card a run that a card in another repository or tenant sent. Cards of one repository that
  share a key keep seeing each other's runs, as the owner decided on 2026-12-22 (#583).

## Affected users and systems

Card reads through CFactory's MCP tools (work item, timeline, rollups, anomalies), so also RFactory's card answers and review.
Merging a release to `main` deploys CFactory to production.

## Constraints

- An older session must still not move the card (#715), nor another task's report (#737).
- The repository and tenant separation of #583, #684 and #710 stays.
- No database migration.

## Open questions

None.

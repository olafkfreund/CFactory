---
status: approved
issue: 644
author: olafkfreund
---

# Intent: a description edit during an unsettled issue create is refused, not lost

## Problem

On a card that tracks an issue, the description is the issue body (#585). An edit is written to the issue first, or refused with `description_conflict`, so the card never holds a body its issue does not.

One window is not covered. When a card's issue create is sent and its result is unknown (a lost response, a timeout, a 5xx), the card keeps `issue_create_attempt` and has no `issue_ref` yet. In that window:

1. `update_card` with a new description stores it locally and answers normally; nothing is pushed, because there is no `issue_ref`.
2. After the 120 s grace, the sync finds the issue by its marker and mirrors the issue body, which holds the old text, over the card.

The accepted edit is gone and no error is recorded. Found in a bug hunt on #638 and confirmed with a failing test against `dev` at e01d550.

## Proposed outcome

- **O1.** While a card has an unsettled issue create that a sync can still recover, a call that changes its description is refused as a whole with `description_conflict` and a message that says an issue is being created; nothing is stored.
- **O2.** REST and MCP refuse it the same way (409 with the reason and message; `{"error", "reason"}`).
- **O3.** The refusal also holds when the create becomes unsettled between the call's first read of the card and its write.
- **O4.** Every other edit in that window, and a call that sends the description the card already has, works as today.
- **O5.** Where no sync can recover the issue (a GitLab or other non-GitHub host, sync turned off, a deleted or changed target), the edit is accepted as today and nothing overwrites it later.

## Affected users and systems

People and agents that edit card descriptions over REST or MCP on tenants with issue sync on.

## Constraints

- The whole call is refused, as for the other description conflicts: no partial write.
- No new card field and no schema change.
- No request to the git host is added.

## Open questions

None.

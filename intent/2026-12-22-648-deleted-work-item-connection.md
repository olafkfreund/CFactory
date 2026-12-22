---
status: approved
issue: 648
author: olafkfreund
---

# Intent: free a card whose pinned work-item connection was deleted

## Problem

A card has an unsettled issue create on a mixed connection: the create lost its
answer, so the card is pinned to the work-item connection it was sent to. An
admin then detaches that work-item connection from the code connection and
deletes it. The card now answers `409 target_locked` to a move to another
repository and to setting `issue_ref`, and recovery can never run: a re-created
connection gets a new id.

#646 frees a card whose pinned repository or connection was deleted. It misses
this case because the pinned repository and its code connection still exist. The
lookup resolves the repository, finds a different tracker, and reports the target
as "changed", which is treated as reversible.

Observed on `dev` (a9a29c0) with a temporary test, not committed: the `PATCH`
answered `409 target_locked`.

Two corrections to the issue text:

- The "unresolved side" is not what happens. A connection cannot be deleted while
  another references it, and after detaching, the lookup resolves the code side.
- The card is not locked for good. Deleting the pinned repository as well makes
  the #646 release apply (observed in the same test). That also removes a
  repository the admin may still want.

## Proposed outcome

- **O1.** After the pinned work-item connection is deleted, a REST `PATCH` that
  moves the card to another repository succeeds, under the #646 rule: the same
  project on the same host keeps the pending attempt, any other move clears it.
- **O2.** While the pinned connection still exists (only detached or changed),
  the card stays locked, as today.
- **O3.** Sync alone never clears the attempt or opens a second issue, and the
  MCP tools still answer `target_locked`.

## Affected users and systems

CFactory admins and card users of mixed (code plus work-item) connections. The
card target guard in `apps/backend/cfactory/cards.py`
(`git_target_for_issue_create`).

## Constraints

- No schema change, no new endpoint, no change to project grant checks.
- An attempt is cleared only by an explicit REST write, never in the background.

## Sizing

Heavy: the change widens the duplicate-issue guard that #646's plan graded heavy.
The likely change is small: check that the pinned `connection_id` still exists
for repository pins too, as is already done for pins without a repository. Tried
temporarily on `dev`: the move then succeeds, and the status write-back, card
access and mixed-connection test files pass (121 tests).

## Open questions

1. Does a deleted work-item connection count as a deleted target?
   - a. Yes, the #646 rule applies (O1). **Recommended.**
   - b. No: keep the lock and only document deleting the pinned repository too.
   - c. Prevent it instead: refuse to detach while an attempt is pending. This
     does not free cards that are already stuck and blocks admin work on a lost
     response.
2. After re-creating the connection, should the card be able to recover without
   leaving its repository?
   - a. No. To avoid a duplicate, the user checks the tracker and, if the issue
     exists, sends `issue_ref` together with the move. **Recommended** (smallest).
   - b. Yes: a `PATCH` naming the current repository re-pins when project and host
     match, and never clears. More code and a second release rule.

Decided by the owner on 2026-12-22 (comment on CFactory#648): 1a and 2a.

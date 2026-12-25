---
status: draft
issue: 724
author: olafkfreund
---

# Intent: GitLab import brings in the backlog, and nothing restricted

## Problem

A GitLab import makes no card. `_PR_KEYS` holds `merge_requests_count`, which
GitLab puts on every issue. With that fixed, only the first 100 issues are read
and the answer says nothing was cut (Factory#4062, vendored provider).

Fixing the import also widens what reaches the board. Every tenant member who
can see the board reads its cards and their comments. GitLab keeps some content
to fewer people: confidential issues, and internal notes.

## Outcome

- One card for each GitLab issue, incident and task, with no duplicates.
- Every page is read up to `CFACTORY_IMPORT_MAX`, and a cut is reported.
- No confidential issue and no internal note is copied to the board, including
  after an issue becomes confidential later.

## Affected

GitLab users of the import, the background poll and card sync. GitHub and Azure
DevOps behave as before.

## Constraints

- The vendored provider is changed only in the Factory hub.
- #725 (one-off import repository) is separate.

## Open questions

None. Content already copied to a card stays; deleting the card is the remedy.

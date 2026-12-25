---
status: approved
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

## Proposed outcome

- **O1.** One card for each GitLab issue, incident and task, with no duplicates.
- **O2.** Every page is read up to `CFACTORY_IMPORT_MAX`, and a cut is reported.
- **O3.** No confidential issue is copied to the board, including new text,
  labels and comments after an issue becomes confidential later.
- **O4.** No internal note is copied to the board.

## Affected

GitLab users of the import, the background poll and card sync. GitHub and Azure
DevOps behave as before.

## Constraints

- The vendored provider is changed only in the Factory hub.
- #725 (one-off import repository) is separate.

## Open questions

None. Content already copied to a card stays; deleting the card is the remedy.

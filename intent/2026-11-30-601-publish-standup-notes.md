---
status: approved
issue: 601
author: olafkfreund
---

# Intent: Publish approved RFactory standup notes through CFactory

## Problem

A signed-in RFactory approver can review and download the final standup Markdown. RFactory cannot publish that file to the selected project repository because CFactory has no verified publishing capability. If the connection fails after CFactory creates a branch or pull request, RFactory needs a way to find out what happened without creating a second pull request. [RFactory #58](https://github.com/olafkfreund/RFactory/issues/58)

## Proposed outcome

A signed-in approver explicitly confirms the selected repository, its visibility, the file path, and the exact redacted Markdown in RFactory. CFactory uses its own automation identity to open one pull request from the repository's current default branch, changing only the approved `standups/YYYY-MM-DD.md`. RFactory verifies the result using the operation ID, repository, path, pull request URL and number, and SHA-256 of the committed bytes.

Concurrent requests for the same repository and path cannot create two pull requests. An existing file or pull request is preserved. If a request stops after creating a branch or pull request, the same operation can be checked after a timeout or restart without resending the notes. Identical replay returns the recorded result or progress, and changed input under the same operation ID is refused. A definite no-write result permits a new explicit approval. An uncertain result continues to block another write to that path.

## Affected users and systems

RFactory approvers and standup participants, CFactory's tenant-scoped repository connection, and the selected GitHub repository. RFactory's [draft integration](https://github.com/olafkfreund/RFactory/pull/95) currently uses a fake provider for tests. [Approved RFactory publication plan](https://github.com/olafkfreund/RFactory/blob/feat/58-publish-approved-notes/plan/2026-11-29-58-publish-approved-notes.md)

## Constraints

- Require tenant-scoped write authorization for publication. Recheck current project-to-repository membership, repository identity and visibility at dispatch. Public publication requires an explicit project authorization. Changed or unverifiable visibility invalidates the confirmation.
- Limit the approval to the selected repository, fixed dated path and exact reviewed bytes. Use fixed commit and pull request metadata. Keep note text and credentials out of audit records and error responses.
- Keep status read-only and scoped to an authorized caller. Distinguish a conflict, a refusal, a definite no-write and an unresolved operation. Restart and reconciliation must preserve the duplicate-write protection.
- Verify the contract for replay, concurrent attempts, lost responses and authorization changes. Verify through the normal RFactory page in a separately approved isolated writable repository. Confirm the pull request contains exactly the previewed file and that the existing download still works.

## Open questions

None for the intent. The spec will identify the authoritative source for project authorization and how CFactory verifies the approved project and visibility at dispatch.

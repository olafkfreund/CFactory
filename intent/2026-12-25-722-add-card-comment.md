---
status: approved
issue: 722
author: olafkfreund
---

# Intent: add a comment to a card's linked issue over MCP (#722)

## Problem

CFactory can read a card's issue comments (`cfactory_card_comments`) but no
tool or route can add one. RFactory #217 (comment on a card by voice) is
blocked on that.

## Proposed outcome

- **O1.** `cfactory_add_card_comment` posts exactly the given text on the card's own linked issue on GitHub or GitLab, once, and answers `posted` with the comment id.
- **O2.** It refuses, sending nothing, when the card has no linked issue, the given `issue_ref` is not the card's, the repository or card is not the caller's, or it cannot post the exact text there.
- **O3.** When the host's answer is unclear, the caller gets an error saying the comment may have been posted, and nothing is retried.
- **O4.** Every attempted send is in the audit log, marked failed when rejected or unclear, without the comment text.
- **O5.** It needs write scope, and the REST twin behaves the same.
- **O6.** RFactory's spoken comment reaches the issue after both services are deployed.

## Affected users and systems

CFactory MCP and REST callers; RFactory #217. The configured GitHub or GitLab
project gets a new write (a comment, with the notifications it triggers).

## Constraints

- Reuse the existing provider clients, tenant scoping, SSRF guard and audit log.
- No change to vendored `runners/github/`, to `card_intake.py`, `cards.py`,
  `models.py` or `status_taxonomy.py`, and no database migration.
- The caller's approval is the human gate; CFactory posts only when called.

## Open questions

None blocking. Azure DevOps and Jira are refused in this change (see the spec);
say so if Azure DevOps is needed now.

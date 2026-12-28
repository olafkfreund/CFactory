---
status: approved
issue: 723
author: olafkfreund
---

# Intent: revise a plan that is waiting for approval

## Problem

A person who wants a change to a plan that waits for approval has no way to ask
for it through CFactory, so not from an RFactory call either (RFactory #218).

- `cfactory_update_card` changes the card. The plan PFactory already holds does
  not get the new text.
- PFactory can take new text (`POST /api/plan/sessions/{id}/process`), but no
  CFactory operation sends it.
- PFactory's `/process` has no guard. It also accepts an approved plan, and drops
  the approval. A plan approved or edited after the caller read it would be
  overwritten.

Changing only the plan is not enough. The build and the test get the **card's**
text (`card_intake._brief`, used by `prepare_stage` for all three stages), not
the plan's. A person could approve a changed plan and get a build without the
change.

Read in code on CFactory `dev` (ba34dbb) and PFactory `dev` (f1675aa9), not run.

## Proposed outcome

- **O1.** A caller can read the waiting plan of a card: its text, its status and
  an id of exactly that version.
- **O2.** A caller can send a changed description for that version. The card and
  the plan then hold the same text, and PFactory plans again.
- **O3.** The new plan waits for its own approval. No earlier approval carries over.
- **O4.** A plan that was approved, emitted or changed after it was read is left as
  it is, also when that happens during the call. The caller is told why.
- **O5.** When only the card was changed, or PFactory gave no clear answer, the
  caller is told so, and never that the plan was revised.
- **O6.** Against a PFactory without the guard the plan is not changed, and the
  caller is told to update PFactory.

## Affected users and systems

- People who plan from the board, REST and MCP clients, and RFactory calls.
- PFactory: `/process` needs the guard, and the session answer needs the version
  id. That is a separate PFactory issue and PR, deployed first.
- RFactory #218 starts after both are deployed.

## Constraints

- One exact plan attempt is named, as for a stop (#584), with the same repository
  and role checks and an audit entry.
- PFactory checks the version and the status under the lock that approval uses,
  as it does for `expected_status` on discard (PFactory #1271). The text version
  alone is not enough: an approval does not change the text.
- On a card with a linked issue the description is the issue body, so this writes
  to the git host. The existing rules for that (#585, #644) stay.
- PFactory keeps the original text (`raw_text`) when a plan is edited, and its
  review rules read it. The spec must settle how old text and old acceptance
  criteria are kept from judging the new plan.
- The call to PFactory times out after 10 seconds, and planning may take longer.
- `verify/` is changed only by `factory verify`.

## Open questions

None. The owner approved the four suggestions below on 2026-12-28.

1. Should one call change both the card and the plan? Suggested: yes. The person
   approves one change, and the build cannot miss it.
2. May it change the body of a linked issue? Suggested: yes, as
   `cfactory_update_card` already does. Otherwise it would refuse every card with
   a linked issue.
3. Description only, or also title and acceptance criteria? Suggested:
   description only, which is what #723 and #218 ask for.
4. A rejected plan: suggested to refuse it here. Edit the card and plan it again.

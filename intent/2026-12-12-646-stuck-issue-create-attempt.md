---
status: approved
issue: 646
author: olafkfreund
---

# Intent: a card with a stuck issue-create attempt can always be released

## Problem

When opening an issue loses its answer, the card keeps `issue_create_attempt` so the next sync can look for the issue before posting again. In three situations that search can never run, so the attempt is never settled:

- the provider is not GitHub (GitLab has no recovery search);
- issue sync was turned off for the target after the attempt;
- the pinned repository or connection was deleted.

The card then says "possible duplicate: check the issue tracker" for good and its issue link is locked (`409 target_locked`). The way out the guide names is to set the card's `issue_ref` to the right issue. That works only over REST `PATCH`, and not at all when the pinned target was deleted:

- MCP `cfactory_update_card` refuses the same write with `target_locked`, although its schema offers `issue_ref` for adoption;
- with the pinned repository deleted, the REST adoption fails too, so nothing can release the card.

Found in the plan review for #644.

## Proposed outcome

- **O1.** An MCP client can settle a pending attempt by setting the card's `issue_ref`, under the same rule as REST: same repository, the issue is in the pinned project, the attempt is cleared.
- **O2.** When the pinned target no longer exists, an explicit change of the card's `issue_ref` or `repository_id` (REST or MCP) releases the attempt and applies as an ordinary retarget.
- **O3.** Nothing clears an attempt on its own: without an explicit write the card stays locked, and every write that is refused today for another reason (another repository, an issue outside the pinned project) is still refused while the pinned target exists.
- **O4.** The guide says how to release a stuck card on both surfaces.

## Affected users and systems

CFactory backend: the card patch path (`card_ops.py`), the MCP `cfactory_update_card` tool, `docs/guides/github-card-sync.md`. Users of GitLab targets and anyone who turns sync off or deletes a repository while an attempt is pending.

## Constraints

- No duplicate issue: an attempt must not be cleared in a way that lets a later sync post a second issue where a later recovery could have found the first.
- No schema change, no background job.
- Team tf1788 is changing `card_ops.py` nearby for #644 (the description refusal).

## Open questions

None.

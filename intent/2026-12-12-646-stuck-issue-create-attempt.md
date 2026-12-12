---
status: approved
issue: 646
author: olafkfreund
---

# Intent: a card whose pinned issue target was deleted can be released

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

- **O1.** When the pinned repository or connection no longer exists, an explicit change of the card's `repository_id` over REST frees the card: it moves to the new repository, and the attempt is cleared, or kept and pinned to the new repository when that is the same project on the same host, so a later recovery still finds the first issue.
- **O2.** Nothing clears an attempt on its own: without an explicit write the card stays locked, every MCP write on a locked card is still refused, and every write that is refused today for another reason (another repository, an issue outside the pinned project) is still refused while the pinned target exists.
- **O3.** The guide and the MCP schema say what releases a stuck card on each surface.

## Affected users and systems

CFactory backend: the card patch path (`card_ops.py`), the MCP `cfactory_update_card` tool, `docs/guides/github-card-sync.md`. Users of GitLab targets and anyone who turns sync off or deletes a repository while an attempt is pending.

## Not in this task

Whether an MCP client may write to a card whose issue link is locked by a pending attempt: adopt an issue by setting `issue_ref`, or release the card after its repository was deleted. MCP is refused on purpose today (#574, with a test). Allowing it is an open question for the owner, tracked on #646; until it is answered, adoption and release stay REST-only.

## Known stuck case left open

A pinned target that still exists but no longer matches (for example the work-item connection of a mixed-connection repository was deleted) stays locked. It is filed as a follow-up.

## Constraints

- No duplicate issue: an attempt must not be cleared in a way that lets a later sync post a second issue where a later recovery could have found the first.
- No schema change, no background job.
- Team tf1788 is changing `card_ops.py` nearby for #644 (the description refusal).

## Open questions

None.

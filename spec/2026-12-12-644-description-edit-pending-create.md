---
status: approved
issue: 644
intent: intent/2026-12-12-644-description-edit-pending-create.md
---

# Spec: a description edit during an unsettled issue create is refused, not lost

## Design

All changes are in `apps/backend/cfactory/card_ops.py`.

**D1. One check.** A new module function:

```python
def _refuse_description_during_issue_create(card: Card, fields: dict[str, Any]) -> None:
    if (
        card.issue_create_attempt
        and not card.issue_ref
        and fields["description"] != card.description
    ):
        raise DescriptionNotSavedError(
            "description_conflict",
            "an issue is being created for this card; sync the card and retry",
        )
```

It reads only the card. It makes no target lookup and no host request: `issue_create_attempt` is reserved only when sync is on for the card's target (`pin` in `_sync_issue_create` returns no target otherwise), so a set attempt already means "an issue may exist or is about to".

**D2. Fast path.** `_push_description` calls it first, before the link-change check and before `maybe_push_description`. `update_card` calls `_push_description` only when `"description"` is in the patch, with the card it read before the lock.

**D3. Locked fallback.** In `update_card`'s fallback `prepare`, inside the existing `if "description" in fields:` branch, call it on the locked card before the `issue_sync_on` check. This covers a create that became unsettled after the first read (O3).

**D4. What is refused.** The whole call, as for the other description conflicts: `DescriptionNotSavedError` propagates before `store.update` writes, so no other field of the same call is stored. REST maps it to 409 `{"reason", "message"}` and MCP to `{"error", "reason"}` through the handlers #638 added; no route or tool change.

**D5. What is not refused.** A call without `description`; a call whose `description` equals the card's; any call once the create settled (`issue_ref` set, or the attempt cleared after a definite failure). No audit entry is written for the refusal, as for the link-change refusal: no host write was tried.

**D6. Docs.** `docs/guides/planning-board.md`: the description row of the "what to expect" table (about line 1184) also names this case.

## Alternatives rejected

- Keeping the edit and pushing it after recovery: needs a "local edit pending" marker on the card and a second writer in the recovery path.
- Making recovery keep the card's description when it differs: the issue and the card would then disagree, which #585 forbids.
- Checking `issue_sync_on` as well: a second target lookup under the lock for a state that already implies sync was on.

## Risks

- An edit is refused for as long as the create is unsettled: up to the 120 s grace, then until a sync recovers or re-sends the create. The message says what to do. On a host where recovery cannot list issues (GitLab), the attempt stays until a create succeeds or fails definitely; description edits stay refused for that time. This is the same wait the card's issue link already has.
- A description and an adoption of the pending issue (`allow_issue_adoption`) in one call is refused with this message, not the "separate calls" one. Both ask for separate calls.
- A title edit in the same window is still overwritten on recovery. The title is host-owned by design; out of scope.

## Verification

In `tests/test_github_sync.py`:

- O1: a test replays the lost-response case (the POST reaches the host, the response is lost), then `update_card` with a new description raises `description_conflict`; the card keeps its text and no request is sent. After the grace the sync links the issue and the card and issue agree. Fails before the change (the edit is accepted).
- O2: REST answers 409 with the reason and message, and the MCP `cfactory_update_card` answer carries the same reason and message. Fails before the change.
- O3: the create becomes unsettled between the first read and the locked write (the test's `cards.update` wrapper sets the attempt when called with `expected`); the call raises `description_conflict` and the description is unchanged. Fails before the change.
- O4: in the window, a call that changes `priority` and sends the same description succeeds; the existing description tests in the file pass unchanged.

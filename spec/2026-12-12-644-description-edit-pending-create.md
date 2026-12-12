---
status: approved
issue: 644
intent: intent/2026-12-12-644-description-edit-pending-create.md
---

# Spec: a description edit during an unsettled issue create is refused, not lost

## Design

The edit is lost only where a sync can still find the issue the unsettled create may have opened and mirror it over the card. That recovery (`_recover_pinned_issue` in `github_sync.py`) runs only when the pinned target still resolves, its work-item provider is GitHub and sync is on for it. Everywhere else nothing recovers, nothing re-sends the create, and the attempt stays set; a refusal there would lock the description for good. So the edit is refused only where recovery can run.

**D1. One question, asked in `github_sync.py`.** A new function next to `issue_sync_on`:

```python
def issue_create_recoverable(
    store: CardStore,
    card: Card,
    *,
    settings: Settings | None = None,
    actor: str = SYSTEM_ACTOR,
    audit: AuditStore | None = None,
) -> bool:
    """Whether a sync can still find the issue an unsettled create may have opened."""
    if not card.issue_create_attempt or card.issue_ref:
        return False
    try:
        pinned = IssueCreateTarget.model_validate_json(card.issue_create_target or "")
        target = store.git_target_for_issue_create(
            card, pinned, settings or get_settings(), actor=actor, audit=audit
        )
    except (ValueError, LookupError):  # unreadable pin, changed or deleted target
        return False
    return _recoverable(target)
```

with

```python
def _recoverable(target: GitTarget) -> bool:
    return target.work_item_side.provider == "github" and sync_enabled(target)
```

The provider-and-sync test is one private predicate, `_recoverable(target)`, which `_recover_pinned_issue` also calls for its own guard, so the two cannot drift.

It resolves the same pinned target the recovery resolves, once, and makes no host request. `ValueError` covers an unreadable pin and `GitConfigError` ("issue create target changed"); `LookupError` covers a deleted repository or connection (`GitResourceNotFoundError`). Those mean recovery cannot run, so the answer is no. An `HTTPException` from the grants-mode target check is not caught: it is an authorization answer, as in the sync itself.

**D2. One check in `card_ops.py`.**

```python
def _refuse_description_during_issue_create(
    store: CardStore, ctx: AuditContext, card: Card, fields: dict[str, Any]
) -> None:
    if fields["description"] != card.description and issue_create_recoverable(
        store, card, actor=ctx.actor, audit=ctx.audit
    ):
        raise DescriptionNotSavedError(
            "description_conflict",
            "an issue is being created for this card; sync the card and retry",
        )
```

The cheap comparison comes first, so a call that does not change the description makes no lookup.

**D3. Fast path.** `_push_description` calls it first, before the link-change check and before `maybe_push_description`. `update_card` calls `_push_description` only when `"description"` is in the patch, with the card it read before the lock.

**D4. Locked fallback.** In `update_card`'s fallback `prepare`, inside the existing `if "description" in fields:` branch, call it on the locked card before the `issue_sync_on` check, which makes the same kind of lookup there today. This covers a create that became unsettled after the first read (O3).

**D5. What is refused.** The whole call, as for the other description conflicts: `DescriptionNotSavedError` propagates before `store.update` writes, so no other field of the same call is stored. REST maps it to 409 `{"reason", "message"}` and MCP to `{"error", "reason"}` through the handlers #638 added; no route or tool change.

**D6. What is not refused.** A call without `description`; a call whose `description` equals the card's; any call once the create settled (`issue_ref` set, or the attempt cleared after a definite failure); and any call on a card whose create cannot be recovered: a GitLab or other non-GitHub work-item host, sync turned off, or a pinned target that changed or was deleted. Those keep today's behaviour: the edit is stored locally and nothing overwrites it. No audit entry is written for the refusal, as for the link-change refusal: no host write was tried.

**D7. Docs.** `docs/guides/planning-board.md`: the description row of the "what to expect" table (about line 1184) also names this case.

## Alternatives rejected

- Refusing on `issue_create_attempt` alone, without the target lookup: on GitLab, with sync off, or after the target was deleted the attempt never clears, so the description would be locked for good (plan review r1 F1).
- Keeping the edit and pushing it after recovery: needs a "local edit pending" marker on the card and a second writer in the recovery path.
- Making recovery keep the card's description when it differs: the issue and the card would then disagree, which #585 forbids.
- Clearing attempts that can never settle: a separate problem with its own issue.

## Risks

- On a recoverable card an edit is refused for as long as the create is unsettled: the 120 s grace, then until a sync recovers the issue or re-sends the create. The message says what to do.
- Where recovery cannot run, the attempt stays set and the card stays without an issue link. That is today's behaviour and is not changed here; description edits stay possible there.
- In grants mode the lookup runs the target check, so a person without access to the pinned target gets 403 for a description change on such a card, where today the edit succeeds and is later overwritten. Accepted: the alternative is a silent loss.
- A description and an adoption of the pending issue (`allow_issue_adoption`) in one call is refused with this message, not the "separate calls" one. Both ask for separate calls.
- A title edit in the same window is still overwritten on recovery. The title is host-owned by design; out of scope.

## Verification

In `tests/test_github_sync.py`:

- O1: a test replays the lost-response case (the POST reaches the host, the response is lost), then `update_card` with a new description raises `description_conflict`; the card keeps its text and no request is sent. After the grace the sync links the issue and the card and issue agree. Fails before the change (the edit is accepted).
- O2: REST answers 409 with the reason and message, and the MCP `cfactory_update_card` answer is exactly `{"error": <that message>, "reason": "description_conflict"}`. Fails before the change.
- O3: the create becomes unsettled between the first read and the locked write (the test's `cards.update` wrapper sets the attempt and its pin when called with `expected`); the call raises `description_conflict` and the description is unchanged. Fails before the change.
- O4: in the window, a call that changes `priority` and sends the same description succeeds; the existing description tests in the file pass unchanged.
- O5: for a GitLab target and for a GitHub target whose sync was turned off after the pin, the edit is accepted and stored; a later sync past the grace sends nothing, settles nothing, and the card still has the new description. Passes before and after the change.

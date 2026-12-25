---
status: approved
issue: 704
intent: intent/2026-12-23-704-pfactory-event-settles-plan.md
---

# Spec: match a PFactory event by its plan session (#704)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

All in `apps/backend/cfactory/`.

**Who holds a session.** `CardStore.list_by_plan_session(session_id)` returns
the store's cards whose `stage_runs.plan` holds the session as `upstream_id`,
`listed_id` (before #700) or `ref` (before #673). Soft-deleted cards count.

**The session decides.** For a `pfactory` event, `apply_status` asks for the
holders first, on every event, progress events too.

- Holders exist: the key lookup (`_card_for_event`) is not run.
  - Two or more holders: nothing is written.
  - One holder joined on the item's key: the existing code of `apply_status`
    runs for that card, so its status write-back is as before.
  - One holder not joined on the key: only its `plan` stage is settled, from a
    view holding only this event's plan slice, the way the poll does it
    (`_settle(..., polled=True)`, then `_advance` and `_write_polled_status`,
    only if `plan` was settled). Worker heartbeats do nothing.
  - A deleted holder counts and is never written: the store refuses the write.
- No holder: the key lookup runs as before.

**A foreign session does not settle an attempt.** The key lookup alone can still
find a card whose current attempt sent another session. So `_stale` also calls
the plan slice stale when the attempt has a session (`upstream_id` or
`listed_id`) and the slice names a different one. This also covers a later
AIFactory or TFactory event on a work item that still holds the foreign slice.

**Tenant.** With multi-tenancy on, the holder search uses
`cards.scoped(cards.tenant)`. The unbound relay socket passes an unscoped store;
this makes it `default`. Settings are resolved with `settings or get_settings()`
first, because neither entrance passes them.

`_settle` is unchanged, so a stopped or settled stage is not written again and
`discarded` ends a `stopping` plan (#696, #700).

## Alternatives rejected

- Fall through to the key lookup when the session match settles nothing: it can
  settle another card with this card's event.
- Look up by `correlation_key == task_id`: misses every second plan and every
  issue card.
- A correlation field on PFactory's ingest: two repositories, and `task_id`
  already names the attempt.
- A session table or index: the card table is small.
- Look up only for ended sessions: a progress event of a held session would then
  reach the card on the key.

## Risks

- One more query on the `cards` table for every PFactory event.
- Two cards that hold one session (PFactory lost its counter) get no event
  result. The poll settles neither, as today.
- An attempt with no `upstream_id` and no `listed_id` is judged by the earlier
  history rule only.
- A foreign session can still change the status of a card on the same key, in
  the existing write-back, when no stage of it is in flight. It settles no plan
  stage. This predates the change.
- On the unbound relay socket the key lookup still searches every tenant. It
  predates the change and needs its own issue. It can no longer settle a plan
  attempt that sent another session.
- A holder that shares its key with cards of another repository reads only the
  events it owns. If the event cannot be attributed, the poll finishes it.
- Other tenants without a bound relay socket wait for the poll: PFactory sends
  no tenant header.

## Verification

In `tests/test_card_pfactory_event.py`, keyed by the intent:

- O1: the card's own event settles and advances, also for a rejected, failed or
  discarded plan and for older attempt records.
- O2: other sessions, heartbeats and non-final statuses, a stopped plan.
- O3: both real entrances with multi-tenancy on; holders against the key card.
- O4: event then poll, and poll then event.

Model `cfactory-card-lifecycle`: no new state or transition. The change delivers
`plan succeeds`, `plan fails` and `plan is stuck` from the event, then
`dispatch` of the queued `code` stage. The progress property "a dispatched plan
stage settles" relies on them.

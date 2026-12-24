---
status: approved
issue: 1718
---

# Intent: a late event from an older attempt keeps the newer result (TFactory#1718)

## Problem

A rerun of a verify reports to CFactory under the same task id as the run before
it. `WorkItemStore.upsert_from_event` (store.py) applies events in arrival order.
A late event from the older attempt therefore replaces the newer verdict, and the
route then writes it onto the planning card.

Reproduced on `origin/dev` with a failing test: `triaged` at 16:00, then
`triage_failed` at 15:00 with another event id, leaves the slice at
`triage_failed`. The API answers `accepted`.

This is outcome O5 of the approved TFactory#1718 epic intent. The other outcomes
are TFactory's.

## Proposed outcome

- **O1.** A late event from an older attempt does not replace a newer attempt's
  result in CFactory and does not move the card.
- **O2.** Events that carry no order are accepted as today.
- **O3.** The card ends with the status of the item CFactory stores last, also
  when two deliveries are handled at once.

## Affected users and systems

CFactory's event ingest. Anyone reading a verdict on a card or work item after a
rerun or a handback round.

## Constraints

- No database change.
- No TFactory change.
- The event is untrusted input.

## Open questions

None open. Decided by the manager on the owner's pre-approval of 2026-12-23:

1. Order by the event's `time`. TFactory's envelope has no attempt number.
   `dispatch_id` is random and only feeds the event id. `time` is the moment the
   run reached its end, and reruns do not overlap (TFactory#1853). A new field
   in both repositories is not worth it.
2. An event sent without a time takes no part in the ordering, in both
   directions: it is applied, and once stored it blocks no later event.
3. Two deliveries at once can already leave the older status on the card on
   `dev`, without any late event. A forced interleaving shows it. This task
   closes it, because O1 does not hold without it.
4. The rule covers TFactory only. The `time` meaning of the other services was
   not checked, and the issue is about TFactory reruns.

---
status: approved
issue: 1718
intent: intent/2026-12-24-1718-completion-attempt-order.md
---

# Spec: a late event from an older attempt keeps the newer result (TFactory#1718)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. An incoming event is late when all of these hold:
   - it is from TFactory, has an `id` and a time of its own, and is not a
     worker event or a worker heartbeat (`worker_progress`);
   - the timeline holds a TFactory event with an `id` and a time of its own,
     not a worker event, with the same `task_id` and `project_id`, and a
     strictly later time (the same instant is not late);
   - that stored time is at most 5 minutes ahead of CFactory's clock.
2. A late event is added to the timeline in time order, before the first later
   entry of any service, so the last entry stays the newest (the board reads
   its age from it). It changes no slice and keeps `updated_at`, so the stall
   clock (#105) does not restart. CFactory logs a warning.
   `upsert_from_event` returns `applied=False`, so there is no card write, no
   sequence step and no push. The API answers `duplicate`.
3. The check runs inside the row-locked write, so an older delivery cannot
   pass it once a newer one is stored.
4. The time compared is `updated_at`, which the model fills from `time` and
   turns into UTC. Pydantic already rejects a value that is not a time.
5. The model fills a missing time with the arrival time. It now remembers that
   (`CompletionEvent.untimed`, private, not in any response). The store writes
   `"untimed": true` on that timeline entry. An event with only `updated_at`
   has a time. Entries stored before this change have no mark and keep their
   meaning: their stored time counts.
6. The card write runs outside the row lock. An older delivery stored first
   can write the card last. This happens on `dev` today. So after each card
   write the store is read again, and the write is repeated if a slice status or
   the timeline changed, at most 3 writes. The timeline counts because two cards
   can share one item, and each card reads its own events from it
   (`WorkItemStore.apply_latest`). Whoever writes
   the card last reads after that write, so it sees every stored status. Both
   the API and the live-feed bridge use it. The push sends the item last read.

No database change and no migration: the mark is one more key in the JSON
timeline.

## Alternatives rejected

- A new attempt number in the envelope. It needs a TFactory counter that does
  not exist, and old events would still need this time rule or none.
- A lock around the store write and the card write. None exists, and an
  in-process one does not cover a second replica.
- A column for the newest time. It needs a migration and repeats the timeline.
- Drop the late event. The history and its cost figures would be lost.
- A new `stale` response value. It changes the response enum for no reader:
  TFactory only looks at the HTTP status.

## Risks

- Pod clocks. Attempts are minutes apart and pods use NTP.
- A result judged late is not delayed, it is lost from the slice: the sender
  gets 200 `duplicate` and does not resend. Only a rerun brings a new result.
- Any accepted sender can post a time up to 5 minutes ahead and so block real
  results for that long. A time further ahead is ignored until the clock is
  within 5 minutes of it. In `events_auth_mode=warn` or with an open keystore
  that includes a sender with no factory key. Such a sender can already post any
  verdict.
- A late event's workers and cost stay out of the slice. The timeline keeps them.
- Events from the live-feed bridge have no `id` and keep arrival order.
- The card status follows the newest item. A stage record settled by the older
  result first keeps that result, as with two deliveries one after the other.
- If the item changes during all 3 writes of one delivery, the card can keep an
  older status until the next event. That needs at least three more events for
  one work item within one request. A warning is logged.
- Two pushes to the browser can still cross. A refresh corrects it.
- The poll path (`apply_listed_results`) is not changed and not checked for
  the same race.
- Old timeline entries stamped on arrival count as timed.
- Each applied event costs one more read of the item.
- A future TFactory path that sends a changed result with an earlier time would
  be recorded but not shown. None was found.

## Verification

`tests/test_event_attempt_order.py`, on SQLite: the late event through the store
and the API, each case outside the rule, untimed events both ways, a forged
future time, `updated_at`, and the 3-write bound.
`tests/test_card_intake.py`: a late result does not move the card, and a forced
interleaving of two deliveries. `tests/test_upstream_ws.py`: the same for the
bridge. Then the full suite, and the card lifecycle model is run again because
`models.py` changes.

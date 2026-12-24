---
status: draft
issue: 1718
intent: intent/2026-12-24-1718-completion-attempt-order.md
---

# Spec: a late event from an older attempt keeps the newer result (TFactory#1718)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. An incoming event is late when all of these hold:
   - it is from TFactory, has an `id`, and is not a worker event or a worker
     heartbeat (`worker_progress`);
   - the timeline holds a TFactory event with an `id`, not a worker event, with
     the same `task_id` and `project_id`, and a later time;
   - that stored time is at most 5 minutes ahead of CFactory's clock.
2. A late event is added to the timeline in time order, before the first later
   entry, so the last entry stays the newest (the board reads its age from it).
   It changes nothing else in the slice. CFactory logs a warning.
   `upsert_from_event` returns `applied=False`, so there is no card write, no
   sequence step and no push. The API answers `duplicate`.
3. The check runs inside the row-locked write, so two deliveries at once cannot
   both pass it.
4. The time compared is `updated_at`, which the model fills from `time` and
   turns into UTC. Pydantic already rejects a value that is not a time.

No database change: the timeline already stores every event with its time.

## Alternatives rejected

- A new attempt number in the envelope. It needs a TFactory counter that does
  not exist, and old events would still need this time rule or none.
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
- A future TFactory path that sends a changed result with an earlier time would
  be recorded but not shown. None was found.

## Verification

`tests/test_event_attempt_order.py`, on SQLite: the late event through the store
and the API, each case outside the rule, and a forged future time.
`tests/test_card_intake.py`: a late result does not move the card. Then the full
suite.

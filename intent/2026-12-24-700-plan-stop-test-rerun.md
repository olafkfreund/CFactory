---
status: approved
issue: 700
author: olafkfreund
---

# Intent: move a stuck plan stage and a stopped test stage on from CFactory

## Problem

#700 names two things #696 left open. Checked on `dev` (63c0f6f) with tests,
and against PFactory (2f8f4bb0) and TFactory (fdb246a5) on `origin/dev`.

1. A stop of a `plan` stage sends nothing (`card_intake._relay_stop` answers
   `upstream_stop_unsupported`). The stage stays `stopping` and cannot be sent
   again. The reason given, that PFactory has no stop route, is out of date:
   `POST /api/plan/sessions/{id}/discard` ends a session from any status and
   answers 409 while a run holds it. Also, PFactory (`origin/dev` 2f8f4bb0)
   answers a plan ingest with its session: `session_id`, no `task_id`. CFactory
   stores `upstream_id` from `task_id`, so no plan attempt has one.
2. After a test stage is marked ended, pressing **Test** sends a new ingest.
   TFactory answers 409 while the old workspace exists, unless its planner was
   stopped. The new attempt is `failed`. TFactory has a safe re-run,
   `POST /api/tasks/{project:spec}/recover`: it refuses while the task is
   active, its planner runs, its verify Job runs or its lock is held.
   CFactory never calls it for a card.
3. A run without a task id can stay `stopping`. This is true, and CFactory
   cannot fix it: the factory accepted the run (the entry is written
   `dispatched` only after a 2xx), and no id exists to stop or ask about. The
   dispatch receipt lists CFactory's own `run_id`, so it proves nothing about
   the factory.

## Proposed outcome

- **O1.** A person can stop a plan stage from CFactory and then plan again. This
  also works for a plan stage already left `stopping`.
- **O2.** A session PFactory holds for a run, or shows as approved or emitted, is
  not discarded.
- **O3.** A person can send a stopped or marked test again when TFactory accepts
  its own Recover. No second run starts beside a live one.
- **O4.** A re-run is never read as settled from the old run's result, and a
  card with changed text is not answered by the old spec.
- **O5.** A person sees on the stage that an earlier snapshot was tested.

## Not covered

- A run without a task id. It needs the factory to always answer with an id, or
  to be searchable by CFactory's `run_id` (AIFactory, TFactory or PFactory).
- A test TFactory finished with results (`triaged`, `triaged_empty`), or one a
  dead process left active. TFactory's Recover refuses both. TFactory would
  have to change.

- Testing new commits with a re-run. TFactory's Recover uses the old checkout.
  CFactory refuses it after the card's code stage was sent again, but cannot see
  other pushes. The owner is asked to accept this.

## Affected users and systems

People with the `member` role on a card; REST, MCP and both board views.
PFactory and TFactory are called on routes they already have.

## Constraints

Every #696 rule holds. No new column, table, setting, route or tool.

## Open questions

None. Settled in the spec.

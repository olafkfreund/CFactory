---
status: approved
issue: 704
author: olafkfreund
---

# Intent: a PFactory event settles the plan stage of its own card (#704)

## Problem

A card's `plan` stage is settled only by the progress poll. It is at least
10 minutes late, and only runs with `CFACTORY_LIVE_PROGRESS` on. PFactory's
completion event does not settle the stage.

The event does not carry the card's correlation key. It says `pf-<session>`, or
`repo#n` once an epic is emitted. It names the attempt only in `task_id`.

A wrong match would be worse than a late one. A `repo#n` key can be the key of
another card. That card's plan stage would then be settled by a session it never
sent, and its build could start.

## Proposed outcome

- **O1.** The event of a card's current plan session settles that card's `plan`
  stage, and a run continues.
- **O2.** Events of an earlier or unknown session settle no plan stage of a card
  that sent another session. Worker heartbeats and non-final statuses settle
  nothing through the session match.
- **O3.** A session match never crosses a tenant, and an event never picks a
  second card by its key once a card holds its session.
- **O4.** An event and the poll give one result and one next dispatch.

## Affected users and systems

- People who run a plan from a card on the planning board.
- CFactory backend: both event entrances, `POST /api/events` and the upstream
  WebSocket relay.
- PFactory sends what it sends today. It does not change.

## Constraints

- Keep the rules of #696, #700 and #702.
- AIFactory and TFactory events keep their behaviour for their own stages.
- No API or schema change. Do not edit `verify/` by hand.

## Open questions

None.

---
status: approved
issue: 700
intent: intent/2026-12-24-700-plan-stop-test-rerun.md
---

# Spec: plan stop by discard, test re-run by Recover

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

### The session id of a plan

PFactory's ingest answers its dumped `PlanSession`: `session_id`, `status`, no
`task_id`. `_send` stores `upstream_id` from `session_id` for `pfactory`, and
from `task_id` as before for the others. An attempt from before this change has
no `upstream_id`; for `pfactory`, `listed_id` holds the session id and is used
(`_session_id`).

### Stop a plan

`_relay_stop` for `pfactory` with a session id:

1. `GET /api/plan/sessions/{sid}`. Not 2xx, or a body without a non-empty text `status`:
   `upstream_unconfirmed`, nothing is sent, the stage stays `stopping`.
2. Status `approved` or `emitted`: handled as a 409 (`upstream_refused`).
3. `POST .../discard` with `{"actor": "cfactory", "reason": "Stopped from
   CFactory: run <run_id> of <card>"}`. 2xx: stopped. 409: `upstream_refused`,
   the stage goes back to `dispatched`. Anything else: `upstream_unconfirmed`.

A plan run is never marked (unchanged). The board shows **Stop plan**, and the
confirm text says the PFactory session is discarded.

### Send a stopped test again

In `dispatch_stage`, a test ingest answered 409 calls Recover when the newest
attempt of this card that TFactory named (entry, then `history`) is all of:

- `stopped`, or `marked_ended`;
- it has `upstream_id` and `upstream_project`;
- in the same repository;
- sent with the same spec text (`spec_sha`, sha256 of `spec_text`; an attempt
  from before this change has none and is accepted).

A re-run that ended `failed` also qualifies. Nothing is recovered when the
card's `code` stage was sent after the earlier source was taken (`snapshot_at`,
carried from re-run to re-run, else `dispatched_at`): TFactory's Recover does
not fetch, so it would test the old checkout. The reason says to start the test
in TFactory.

Accepted only when the answer has `data.recovered` and `data.autoRestarted`.
The new attempt keeps the old TFactory ids, gets a new `run_id`, stores
`reran: true` and says in `detail` that the spec and source are those of the
earlier run. The note stays through a result, a stop, a refused stop, a mark and
a late result that a person takes: `_merge_run`, `_release_stop` and `stop_stage`
are the only writers of `detail`, and each adds it back. The
stage chip on the board reads `re-ran the earlier snapshot` (`reran` is in
`StageRunSchema`). Without a recorded `spec_sha` the detail adds that a change of
the card's text was not recorded. Refused: the attempt
is `failed`, with TFactory's reason (`autoRestartError` or `detail`), as a 409
is today. A later press tries again.

### A re-run is settled only by a new report

The re-run keeps the TFactory task id, so the work item still holds the old
result. Tried: without a guard, an unrelated AIFactory event marked the running
re-run `failed`. So `_settle` skips a `reran` entry until the timeline holds an
event of that service for this task id (and project id, when the event has
one), not a `worker` heartbeat, with `updated_at` at or after `dispatched_at`. A
poll already checks this (`_fresh`). Until then the card status reads that
stage as running, so the old result does not block the card either.

A discarded plan session can still report after a new plan was sent.
`card_scope` already drops such an event, unless a stage entry of the card has
`ref` equal to the card's key: then the item is not filtered. For that case a
`plan` slice whose task id belongs to an earlier attempt of the stage is ignored
the same way, for the stage and the card status.

### Lifecycle transitions

- `plan`: `stopping` to `stopped`, now confirmed by a PFactory discard;
  `stopping` back to `dispatched` on its refusal. Both shapes exist for `code`
  and `test`; they are new for `plan`.
- `test`: a redispatch after `stopped` or a mark can now reach `dispatched`
  through Recover, reusing the TFactory task id.

No new status.

## Alternatives rejected

- A new "mark" for a run without a task id: nothing proves nothing was started.
- Marking a plan run: a confirmed discard exists.
- An explicit re-run button or flag: more surface; **Test** already means this.
- Recover on every test 409: it would re-run tasks CFactory did not stop.
- Refusing attempts without `spec_sha`: every card stuck today would stay stuck.

## Risks

- A session approved between the read and the discard is discarded. Closing it
  needs an expected status on PFactory's discard.
- A re-run verifies the earlier snapshot. Commits pushed outside CFactory, or
  by a code run sent before that snapshot that finished after it, are not seen,
  and the stage can turn `done`. The stage chip and its detail say so. **The owner is
  asked to accept this**; the alternative is to drop the Recover part.
- An attempt from before this change is re-run even if the card's criteria were
  edited since.
- The code check is by dispatch time, so a code dispatch AIFactory refused also
  stops a Recover.
- A lost Recover answer leaves the attempt `failed` without an id beside a run
  that may be going: CFactory cannot stop it or take its result. A lost ingest
  answer is the same today.
- A Recover that answers `autoRestarted: false` leaves the task `pending` in
  TFactory, which refuses the next Recover. Only TFactory can move it.
- A plan attempt from before this change with no `listed_id` either (before
  #673) has no stored session id. Its stop stays `no_upstream_id`.
- A PFactory session that no longer exists, or a PFactory without the discard
  route, leaves the plan stage `stopping` for good.
- A second plan has a new session id while the card keeps the first key, so its
  events do not reach the card; it settles by poll. Seen in the code, not changed.
- A discarded session can still be processed by a person in PFactory.
- TFactory's clock behind CFactory's: a re-run that fails within the skew is not
  settled by its event. The poll has the same rule.
- Not changed, seen while testing: a test re-sent into a replaced stopped
  workspace also reuses the task id and has no such guard.

## Verification

New tests in `tests/test_card_stage_rerun.py`, updated tests in
`tests/test_card_stage_actions.py`, `cardStop.test.tsx`, and the card lifecycle
model rerun. Fakes and SQLite only. The fake factory answers the PFactory door
with `session_id` and `status`, the real shape.

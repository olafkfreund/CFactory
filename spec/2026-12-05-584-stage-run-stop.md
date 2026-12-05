---
status: approved
issue: 584
intent: intent/2026-12-05-584-stage-run-stop.md
---

# Spec: Run identity on stage_runs and an exact-run stop tool

## Design

All backend paths are under `apps/backend/cfactory/`.

### D1. Entry shape

A plan/code/test entry in `cards.stage_runs` gains six optional keys. Nothing
is removed, and an entry without them stays valid.

| Key | Meaning |
| --- | ------- |
| `run_id` | uuid4 string issued by CFactory, one per attempt |
| `revision` | integer, 1 for a new attempt, +1 on every change to that entry |
| `upstream_id` | the upstream's own `task_id` from the intake response, or null |
| `repository_id` | id of the repository the card resolved to when the attempt was queued, rewritten once with the dispatch-time value; null when the tenant has no repository rows |
| `stop_relay_at` | time the last stop relay was reserved, on `stopping` entries |
| `history` | up to 5 earlier attempts of this stage, newest first, each without its own `history` |

`ref` keeps its meaning (the correlation key from `_upstream_key`).
`upstream_id` is `body["task_id"]` only: the stop route of AIFactory and
TFactory takes that id, and PFactory's plan session has no stop route.

A new attempt (a new `run_id`) is issued:

- in `start_sequence`, for every stage it queues;
- in `_send`, unless the stage's entry on the card it was given is `queued`
  and already has a `run_id` (queued then dispatched is one attempt).

`_send` writes the `run_id` on both its failed and its dispatched record.

`repository_id` comes from the resolution dispatch uses
(`CardStore.resolve_repository`: the card's own repository, else the one its
issue lives in, else the tenant default). `_send` writes it from the card it
dispatches with, so a dispatched attempt names the repository its work was
sent against; after that a move of the card or a change of the default does
not alter it.

### D2. Two new states

`stopping` (reserved, upstream not yet confirmed) and `stopped` (terminal).
Neither is added to `_PENDING`, so `pending_stages` does not count them.

- `_settle` already skips anything that is not `dispatched`, so a late
  completion event cannot turn a `stopping` or `stopped` entry into `done` or
  `failed`. One addition: a `stopping` entry whose upstream slice satisfies
  `is_terminal` (done or failed, not `stuck`) becomes `stopped` with
  `detail: "upstream ended: <status>"`. This is how a stop that the upstream
  could not confirm is resolved.
- `_advance` returns without dispatching while any stage is `stopping` or
  `stopped`. Later stages stay `queued`. This is the hold: it is the stop
  state itself, written in the reservation transaction, so no second field
  can disagree with it.
- `apply_status` does not map the work item's status onto the card while any
  stage is `stopping` or `stopped`; otherwise a late completion would mark a
  stopped card `done`. The check and the status write are one
  `update_stage_runs` call, so a stop that lands in between is seen.
- `refuse_reason` and `start_sequence` refuse with `stage_stopping` while the
  stage (for `run`: any stage) is `stopping`. `dispatch_card` treats
  `stopping` like `dispatched` (no-op). `stopped` is not `done`, so
  `dispatch_stage` and `start_sequence` start a new attempt and still skip
  `done` stages. No change is needed for that beyond D1.
- A card whose stage becomes `stopped` gets card status `blocked`, as a failed
  stage does. Never `ready`: `maybe_dispatch` would send it again.

### D3. One locked write path

`CardStore.update_stage_runs(card_key, mutate)` in `cards.py`: one
transaction that takes the row lock first (the no-op `UPDATE` used by
`locked_investigation`), re-reads the row, calls
`mutate(current_stage_runs)` and writes what it returns. `mutate` returns
`(new_stage_runs, card_fields)` or `None` for no write.

`_write_runs` uses it, so every stage write merges into the row as it is now
instead of the copy the caller read. Inside that merge, per entry:

- stale writer: when the stored `run_id` is not the `run_id` the caller's
  copy of the card had for that stage, the update is dropped. A writer may
  only change, or replace, the attempt it actually read. Entries without
  `run_id` compare equal (null to null), so old entries still settle;
- new `run_id` differs from the stored one: the stored entry (if it has a
  `run_id`) moves to the front of `history`, capped at 5; `revision` is 1;
- same attempt: `revision` is the stored value + 1 (entries without `run_id`
  get no revision);
- stop guard: an update to an entry that is `stopping` or `stopped` is
  dropped unless it carries a different `run_id` (a resume) or sets
  `stopping`/`stopped` itself.

Together these make a stale `_settle` or `_send` unable to overwrite a stop.
When `_send` finds its record was dropped after the upstream accepted the
dispatch (the stored entry is not its `run_id` in `dispatched`), it answers
`dispatched: false`, `ok: false`, reason `superseded`.

### D4. Stop

`card_intake.stop_stage(store, card, stage, run_id, expected_revision, ...)`:

1. Reserve, in one `update_stage_runs` call, before any upstream request:

   | Stored entry | Result |
   | ------------ | ------ |
   | `run_id` not current and not in `history` (also entries with no `run_id`) | refused `run_not_found` |
   | `run_id` only in `history` | refused `already_terminal` |
   | `revision` differs from `expected_revision` | refused `revision_mismatch` |
   | `done`, `failed`, `stopped` | refused `already_terminal` |
   | `queued` | write `stopped` (`detail: "stopped before dispatch"`), card `blocked`; outcome `stopped`, no relay |
   | `dispatched` | write `stopping` and `stop_relay_at`; go to 2 |
   | `stopping`, `stop_relay_at` less than 15 s ago | refused `stop_in_progress` |
   | `stopping`, older | write a new `stop_relay_at`; go to 2 (a retry of the relay) |
   | anything else | refused `not_stoppable` |

   A refusal writes nothing and calls nothing.

2. Relay through `execute_action` with a new action kind `stop_stage`:
   `POST /api/tasks/{upstream_id}/stop` on the entry's `service`
   (`STOP_TASK_ENDPOINT` in `actions.py`, the id percent-encoded except `:`).

   | Upstream answer | Entry | Outcome, reason |
   | --------------- | ----- | --------------- |
   | success | `stopped`, card `blocked` | `stopped` |
   | 404 from `aifactory` (its check covers every replica and Job) | `stopped`, `detail: "upstream_not_running"`, card `blocked` | `stopped`, `upstream_not_running` |
   | 404 from `tfactory` (its check covers one replica's process map only) | stays `stopping` | `stop_accepted`, `upstream_not_running` |
   | anything else, or no answer | stays `stopping` | `stop_accepted`, `upstream_unconfirmed` |
   | service is `pfactory` | stays `stopping`, no request | `stop_accepted`, `upstream_stop_unsupported` |
   | no `upstream_id` | stays `stopping`, no request | `stop_accepted`, `no_upstream_id` |

   The `stopped` write is itself guarded on `run_id` and `stopping`.

   Every relay is reserved under the lock and bumps the revision, so two
   callers cannot relay on the same revision, and the 15 s rule (longer than
   `execute_action`'s 10 s timeout) keeps a retry from overlapping a relay
   that is still in flight. That matters because AIFactory can hand a resumed
   attempt the same task id.

3. Answer `{repository_id, card_key, stage, run_id, revision, outcome,
   reason}` with the revision as stored after the call. Refusals are answers
   (HTTP 200, `outcome: "refused"`), not errors, so the caller always gets the
   identity back. An unknown card is the existing 404.

`repository_id` is part of the identity: it must equal the `repository_id`
recorded on the attempt (D1), which can be null; both surfaces accept null. A
mismatch is `run_not_found`. The comparison is type-strict in one shared
place: `run_id` must be a `str`, `expected_revision` and a non-null
`repository_id` must be exactly `int` (not `bool`, not `float`). Anything else
does not match. The REST body uses strict field types as well.

Approval: the person approves on the RFactory page (the issue's premise).
CFactory's gate is the one the existing stage tools have: the write scope,
plus an audit entry naming the actor.

### D5. Read by identity

`card_intake.find_run(card, stage, run_id)` returns the current entry or the
matching `history` item. The answer is `{repository_id, card_key, stage,
run_id, revision, status, service, dispatched_at, detail, current}`, where
`current` says whether this attempt is still the stage's live entry. No match
raises `StageRefusedError("run_not_found", ...)`, which both surfaces already
map.

### D6. Surfaces

| Operation | REST | MCP | Scope |
| --------- | ---- | --- | ----- |
| stop | `POST /api/cards/{card_key}/actions/stop`, body `{repository_id, stage, run_id, expected_revision}` | `cfactory_stop_card_stage` | write |
| read | `GET /api/cards/{card_key}/stages/{stage}/runs/{run_id}?repository_id=` | `cfactory_get_card_stage_run` | read |

Both go through `card_ops` (`stop_card_stage`, `get_card_stage_run`) and both
get a line in `BOARD_OPERATIONS` (`tests/test_board_parity.py`). A stop that
reserved writes one audit entry of kind `stop_card_stage`, attributed to the
upstream service, `ok` true unless the relay failed. A refusal is not audited,
as with the other stage actions.

`apps/frontend-web/src/api.ts` `StageRunSchema.status` gains `stopping` and
`stopped` (the schema rejects unknown values, which would blank the board),
and `stageBlocker` in `cards.ts` mirrors `stage_stopping`. `openapi.yaml`'s
`stage_runs` description names the new keys and states.
`apps/frontend-web/src/api-contract.json` is regenerated.

## Alternatives rejected

- A `stage_run_attempts` table: needs a migration and a second source of
  truth for five small records per stage. The `history` list answers the read.
- A separate `held` flag on later stages: two fields that must agree. The stop
  state already says it.
- Compare-and-set only for the stop, with `_write_runs` left as a blind write:
  the reservation would be atomic and a concurrent `_settle` could still
  overwrite it.
- Refusing the stop of a running plan stage because PFactory has no stop
  route: the caller would then have no way to hold code and test.
- Deleting the upstream task, or stopping the whole card: excluded by the issue.
- HTTP 409 for a refused stop: the issue asks for the identity in every answer.

## Risks

- `_send` calls the upstream before it writes. If a queued stage is stopped in
  the instant between `_advance` reading the card and `_send` writing, the
  stop wins on the record and the upstream task just started is not tracked.
  The same holds for an explicit stage call that read the card before the
  stop: its record is dropped (`superseded`) and its upstream task is not
  tracked. The window is one HTTP call wide. Closing it needs a dispatch
  reservation taken before the upstream call, which is #617's subject.
- `_settle` reads the service's slice, not the exact attempt, so a stale
  terminal status from an earlier attempt can resolve a `stopping` entry
  early. Same weakness as today's `dispatched` settle; #583 owns the fix.
- PFactory's `stop` can answer success with "Stop requested on the replica
  running it". That is recorded as `stopped` although it is a request.
- AIFactory's `upstream_not_running` is recorded as `stopped`. If it reports
  404 for a task that is about to start, the task runs untracked; its events
  are ignored by the stop guard.
- A TFactory run that answers 404 stays `stopping` until a terminal event
  arrives. If none ever does, the stage stays `stopping` and plan/code/test/run
  refuse it. There is no manual override in this issue.
- A relay that outlives its 10 s client timeout upstream can still land after
  a retry and a resume. The 15 s rule narrows this; it does not exclude it.
- Resuming a stopped test stage sends the same `spec_id`, and TFactory's
  ingest refuses an existing workspace with 409. The resume then records
  `failed` (`dispatch failed: HTTP 409`), as a re-run of a failed test stage
  already does today. A TFactory change, not part of this issue.
- Every stage write now takes a row lock. On SQLite this is the database
  write lock, as for investigations.
- Clients that enumerate stage statuses must accept two new values. The
  cockpit is updated here; RFactory is the requester.

## Verification

New tests in `tests/test_card_stage_actions.py` with `tests/cards_harness.py`:

- the exact run is stopped and the upstream stop is called once with that
  task id;
- a wrong `run_id`, a stale `expected_revision` or a wrong `repository_id` is
  refused with no upstream call and no state change; so is a `run_id` that is
  only in `history`;
- a write from a stale copy of the card (a dispatch record, a settle, the
  card-status write of `apply_status`) does not overwrite a stop;
- a `stuck` event leaves `stopping`;
- `history` keeps five attempts, none nested;
- a queued run is stopped with no upstream call;
- later queued stages are not dispatched by `apply_status` after a stop;
- a late completion event does not settle a stopped run, and does not mark
  the card `done`;
- an unconfirmed relay leaves `stopping`, an immediate retry is refused
  `stop_in_progress`, a later retry confirms it, and a terminal event
  resolves it;
- a `bool`, `float` or numeric-string `expected_revision` stops nothing, over
  both surfaces;
- read by identity returns `stopped` after a resume started a newer run;
- `cfactory_run_card` after a stop creates a new `run_id` and skips `done`
  stages;
- an entry written without `run_id` still settles;
- MCP and REST give the same answers.

Then the whole backend suite, `python scripts/dump_api_contract.py --check`,
and the frontend `npm run typecheck` and `npm test`.

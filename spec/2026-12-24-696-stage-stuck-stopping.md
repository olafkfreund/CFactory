---
status: approved
issue: 696
intent: intent/2026-12-24-696-stage-stuck-stopping.md
---

# Spec: mark a run ended on the existing stop route

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

`POST /api/cards/{card_key}/actions/stop` and `cfactory_stop_card_stage` take one
new optional boolean, `mark_ended` (default false, strict). It says
"I checked, this run is over", and any caller with write scope can send it. Without it nothing changes. Scope, access check and
the full run identity are those of the stop.

`card_intake._reserve_stop` and `stop_stage`, with `mark_ended`:

| Stored stage | Behaviour |
|---|---|
| `stopped` with `ended` (the factory reported the end) | after the 15 s relay grace: stage takes `done` or `failed` from `ended`, nothing is sent, outcome `ended` |
| `stopping` | the stop is sent again first, as a normal stop |
| then confirmed (2xx) | `stopped` as today, no mark |
| then 409 | refused `upstream_refused`, stays `stopping`, never marked |
| then 404, service `tfactory` | `stopped`, marked |
| then no answer to a request that was attempted (status 0, 502, 503, 504), `tfactory`, 15 min after the first stop request | `stopped`, marked |
| then nothing was sent (no task id, or the send window was over) | `stop_accepted`, never marked |
| then anything else, also 401 or 500 | `stop_accepted`, `detail` says why no mark |
| `dispatched` or `queued` | refused `not_stopping` |

Every other state and every identity mismatch answers as today.

- The first stop request is stored as `stop_requested_at` in the entry (JSON).
  Only an entry without the key (written before this change) falls back to its
  `stop_relay_at`.
- Decided by the manager on the owner's pre-approval of 2026-12-23: a stop the
  factory refuses with 409 sets `stop_requested_at` to null, on a released
  (`dispatched`) entry and on one that stays `stopping`. The refusal says the run
  is alive, so the next stop starts a new 15 minutes. The null is kept, so the
  fallback cannot bring the old time back.
- A mark needs a stop that was really sent. Status 0 counts only when the request
  was attempted. The test is the presence of the `steps` key, not its content:
  `execute_action` returns `"steps": []` when the first request raises, and no
  `steps` key when it refuses before sending.
- A marked entry carries `marked_ended: true` and a `detail` naming the reason.
- A terminal report that arrives after a mark is stored as `ended` (`_settle`);
  the status stays `stopped`. Without this the mark would lose the result. The
  poll does not read stopped stages, so only the completion event does this. The
  write keeps `status: stopped`, or the stop-state guard of `_merge_run` drops it.
  A later event writes nothing: `ended` and the revision stay.
- Card status: a mark leaves `blocked`. Taking a result uses the same rule as a
  refused stop's release (`_release_stop`), now one shared function. A queued next
  stage does not start by itself; the person presses its button. Until then the
  card shows `in_progress`.
- Audit: every write that sets `marked_ended` adds one `mark_card_stage_ended`
  entry in the same transaction, with `ok` true and status code 0. This covers the
  mark and taking `done` or `failed`, also on a stage that was never marked. A
  relayed stop keeps its own `stop_card_stage` entry, with `ok` false after a
  mark. Taking a result sends nothing and adds no `stop_card_stage` entry.
- Decided by the manager on the owner's pre-approval of 2026-12-23: REST and MCP
  both refuse a `mark_ended` that is present and is not a real boolean (`"true"`,
  `1`, `null`). Nothing is read or sent. REST answers 422 (`StrictBool`). MCP
  passes the raw value to `card_ops.stop_card_stage`, which raises
  `InvalidMarkEndedError`; the tool answers `reason: "invalid_mark_ended"`, the
  same way as `invalid_agent`. MCP does not check argument types against the tool
  schema, so this check is needed. Treating such a value as `false` would send a
  normal stop to a live run the caller only meant to mark.
- Decided by the manager on the owner's pre-approval of 2026-12-23: a mark must
  not look like a confirmed stop. The status stays `stopped`, and the stored
  `marked_ended` tells the two apart. A `stopped` answer for a marked entry has
  `detail: "marked ended, not confirmed"`; a confirmed stop has no `detail`. The
  notice shows that text, and the chip of a `stopped` marked stage adds it. The
  confirm text says the factory did not confirm the end and the run may still go
  on. No new field in the answer and no new route.
- Lifecycle: two new transitions, both only on an explicit `mark_ended` request by
  a write-scope caller (REST or MCP, so an agent too): `stopping` to `stopped`
  without a factory answer that confirms it, and `stopped` to `done`/`failed` from
  the factory's own report. A report may also add `ended` to a marked entry, with
  no change of status. The model `model-cfactory-card-lifecycle` covers no
  stops, so it is rerun for the changed source but not extended.
- Board: a `test` stage that is `stopping`, and a `code` or `test` stage that is
  `stopped` with `ended`, show **Mark <stage> ended** with a second confirm. For
  the first the confirm text gives the warning above. For
  the second the confirm text names the reported result, as a stage stopped on
  purpose can have `ended` `cancelled` and would then become `failed`. The server
  decides; the banner shows its reason.

### If the run is alive after a mark

TFactory answers 409 to a second ingest while the first workspace exists, unless
it is a stopped planner. So the new attempt is recorded `failed` and no second run
starts (read from TFactory `dev`, `create_spec_ingest_workspace`; one replica, as
TFactory assumes). The old run's later report is stored as `ended` and a person
can take it. It cannot be taken once a new attempt has replaced the marked one. No
new relay is sent for a marked run.

### Sending the test again after a mark

It usually fails with 409, also when the old run has finished or died. The mark
ends the stuck state; it does not give a new run. The way out is TFactory's
Recover on the task (`POST /api/tasks/{id}/recover`, which re-runs an ingested
task), then taking its report. This was read from TFactory `dev`, not run.
Follow-up to file: let CFactory start that re-run, or let TFactory accept a second
ingest of an ended workspace.

## Alternatives rejected

- Treat a TFactory 404 as stopped: it answers 404 for a running verify stage.
- Let a late `done` write `done` by itself: breaks #584's rule that a report does
  not move a stopped run to done.
- Mark `code` or `plan` runs without a report: AIFactory makes a new task for a
  card without an issue number, so two builds could run. PFactory has not been
  checked for a second-session guard.
- A new route or MCP tool: the stop already has the identity, scope and audit.
- A timer that marks by itself: hides a run with nobody looking.

## Risks

- A person marks a live test run: it keeps running. Its report is kept, but is lost
  to the stage if the person sends the test again first.
- A `code` stage can still stay `stopping` while AIFactory is silent; a repeat stop
  or a report ends it. A `plan` stage (`upstream_stop_unsupported`) and a run with
  no task id (`no_upstream_id`, `code` or `test`) are not helped by a repeat stop
  or by a mark: only a report ends them. They can stay `stopping` for good.
  Follow-up to file.
- `fix/tf1718-completion-order` (TFactory#1718) edits `store.py`, `models.py`,
  `routes_events.py` and `upstream_ws.py`. No source file overlaps. Both branches
  change `verify/ledger.tsv` and `verify/history.tsv`.

## Verification

- O1: tests for 404, silence before and after 15 min, 401, 500, 409, confirmed
  retry, no task id, send window over, status 0 with and without an attempt, and
  an entry written before this change.
- O2: tests for a late `completed` and `failed` then the mark, for a report after
  a mark, for the 15 s grace, and for a queued next stage.
- O3: tests for a `code` run not marked, a stale `run_id`, a second test answered
  409.
- O4: MCP and REST boolean tests (`"true"` and `1` on a `dispatched` stage stop
  nothing), audit rows for a mark and for a taken result, board and backlog
  click-through tests.
- A mark never reads as confirmed: answer, notice, chip and confirm text, and a
  confirmed stop reads as before.
- A 409 restarts the 15 minutes: on a first stop and on a retry.

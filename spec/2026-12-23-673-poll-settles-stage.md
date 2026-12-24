---
status: approved
issue: 673
intent: intent/2026-12-23-673-poll-settles-stage.md
---

# Spec: a polled result finishes the card's stage

## Design

`card_intake.apply_polled(cards, items)` takes the adapter items of one listing.
It reuses `_settle` and `_advance`.
Only the poll loop calls it, through `card_ops.settle_polled`, which audits any
dispatch as an event would and logs, never raises, a failure. It runs only with
`CFACTORY_LIVE_PROGRESS` on (the gitops manifest sets it).

`POST /api/refresh` does not call it. It needs only a read key, and settling can
dispatch paid work for any tenant.

It reads the listed items, not the stored work item. So a failed or partial
listing changes nothing, and reconcile or pruning can never settle a stage.
The work item handed to `_settle` holds only the one matched stage, so an old
slice of another stage cannot settle it.

### What is a final result

Each adapter sets `result` on its item, or leaves it empty.

| Factory | Final when | Why |
|---|---|---|
| PFactory | session `status` is `emitted`, `failed` or `rejected` | The board column also shows `approved` as done, and no event is sent for it. |
| AIFactory | a done or failed status; or `human_review` with reason `completed` or `errors` | The list shows a finished build as `human_review`. |
| TFactory | a done or failed status | |

`stuck` and `stalled` are never final here.

### The wait

A listed result is acted on only after it has been listed, unchanged, for 10
minutes. The first sighting is kept on the entry (`polled`: run, result, time);
another result, or a listing that is not final, starts again. The revision does
not change, so a person's stop is not refused.

The reason is AIFactory: its list derives `human_review`/`completed` from
`task_logs.json` as soon as coding or validation is complete, before the
completion gate can turn the build into `failed`. Its `updatedAt` is the task
directory's mtime, so an age taken from it proves nothing.

### Which card and attempt

Only a `dispatched` or `stopping` entry is settled. It is matched on the task id:
a new entry field `listed_id` (from the intake answer's `task_id`,
`session_id` or `spec_id`), else `upstream_id` or `ref` (also without its
`af-` or `pf-` prefix), and for TFactory the card key, which is sent as
`spec_id`. Nothing is settled when two listed rows have the id, or when two
stage records claim it. Every card with a dispatch record in every tenant is
counted, whether its stage is in flight or not, soft-deleted cards too. A
soft-deleted card itself is not settled. The write goes through the card's
tenant-scoped store.

A TFactory id repeats across TFactory projects. So a TFactory result also needs
the entry's `upstream_project` (recorded since #672) to equal the row's project.
Without a project on either side the poll does not settle it.

### Freshness

AIFactory and TFactory can reuse a task id. Their row's `updated_at` must be
later than the entry's `dispatched_at`; a time without a zone is read as UTC.
PFactory makes a new session id on every ingest, so the id is enough.

### Once only

Every write by the poll checks the attempt again under the card's row lock: the
same run id, still in flight. Nothing is written when nothing changed.

`_settle` already runs under the card's row lock. Sending had no reservation, so
two callers could both send a queued stage. Every send now takes a claim
(`claimed_at`) in one locked write, just before the request (decided by the
manager on the owner's pre-approval of 2026-12-23):

- A queued attempt is claimed only if it is still as the caller read it.
- An advance also needs: no stage dispatched, failed, stopping or stopped, and
  no earlier stage queued, in the same write.
- While the claim is active (15 s, longer than the 10 s send timeout), a stop is
  refused (`stop_in_progress`), and a person's `run` or stage action is refused
  with a try-again conflict (`stage_already_running`). A `run` that read the
  card earlier cannot requeue the stage either.
- After that the claim has no effect. A process that died between claim and send
  leaves a queued stage that a person can run or stop.
- A claim older than 5 s when the request is about to go out sends nothing: the
  same send window `stop_stage` uses.
- The claim does not change the revision.

The poller also goes on only when its own `_settle` call changed that stage: if
an event or a stop settled it meanwhile, the poll writes nothing more.

### The card status

The poll lists one stage, so it cannot map a whole work item. It makes the
slices from the stage records and uses `card_status_for`, the function an event
uses (decided by the manager on the owner's pre-approval of 2026-12-23):

| Stage record | Slice |
|---|---|
| `dispatched` | `running` |
| `done` | `completed` |
| `failed`, was dispatched | `failed` |
| `failed`, the dispatch was refused | none: no task exists |
| `queued` or no record | none |
| any `stopping` or `stopped` | the card status is left as it is |

`remaining` is true when a stage is `queued` or `dispatched`, as for an event.
The status is written in the same locked write as the verdict, and again after
the advance, which writes its own.

A table test runs the event path and the poll path on every combination and
compares them. One result of that rule looks wrong and is today's event
behaviour: a finished build whose test dispatch is refused shows `done`.

### Stranded cards

An entry without the `listed_id` key was dispatched before this change. Polling
settles it and writes the card status, and does not advance. Queued stages stay
queued, and a person presses `run`.

### After #675

#675 makes `_settle` record the verdict (`ended`) on a stage it moves from
`stopping` to `stopped`, and releases a refused stop. A polled verdict goes
through `_settle`, so the release restores it too.

## Alternatives rejected

- Settle inside `upsert_snapshot`: puts card and dispatch logic in the work
  item store.
- Call `apply_status` with the stored work item: its card scoping rebuilds the
  item from events, so a polled result with no event disappears; and old slices
  of other stages could settle them.
- A second settle routine in `progress.py`: two places to keep in step.
- Settle from refresh for a write key only: more code, and the poll loop
  already does the work where it is on.
- Settle on first sight: can mark a build done, and dispatch its test, before
  AIFactory has decided that it failed.
- Map the status with `card_status_for` on the one listed stage: it cannot see a
  failed or running stage, and would mark such a card `done`.
- A separate status rule for the poll: it drifted from the event rule.
- Claim only in `_advance`: a person's action could still send the same stage.
- Bump the revision on a claim: revisions of every dispatch would change.
- Settle a TFactory entry without a project when the id looks unique: a task
  from a deleted or unknown card can share it.
- Age from the row's `updated_at` instead of a first sighting: see "The wait".
- Compare times for PFactory: its list has only `created_at`, which is earlier
  than `dispatched_at` for the session the dispatch itself made.
- A new table or a deploy timestamp setting: the missing `listed_id` key
  already marks old entries.

## Risks

- A wrong match could dispatch a build or a test run that costs money. The
  guards are: in-flight only, one id match, a fresh time, final results only.
- Some cards stay stranded, which is today's behaviour: an old PFactory entry
  keyed on an issue; a TFactory card key used by two tenants (likely for low
  numbers when multi-tenant is on); tasks listed only under an extra org key,
  which polling does not read; an AIFactory row whose `updated_at` did not move
  after dispatch (it is the task directory's mtime).
- TFactory entries without `upstream_project` are never settled by the poll.
  This includes every entry dispatched before #672.
- The same TFactory project can hold a task with the same spec id that no card
  here sent. The fresh time is then the only guard.
- Two people's actions on a stage that is not queued can still both send, as
  today.
- A process that dies after claiming blocks `run` and `stop` on that stage for
  15 s.
- A claim that is too old sends nothing. After a polled result no later poll
  retries it, so the stage stays `queued` until a person presses `run`.
- The send window bounds a 10 s timeout that applies per network operation.
- After a settle without dispatch, a late event for that card still dispatches
  the queued stage, as it does today.
- The wait is a bound, not a proof. If AIFactory took more than 10 minutes to
  decide, polling would settle the earlier reading. An explicit "completion
  decided" field in its list would remove this; that is an AIFactory change.
- With live progress off nothing is settled by polling, as today.
- A lost event now takes about 10 minutes longer to be made up.
- Each listing reads every card that has a dispatch record (cards without one
  are skipped in SQL). Fine at today's size.
- `card_intake.py` and `cards.py` are covered by the card lifecycle model, so
  its recorded evidence must be run again, by the manager after the code commit.
  No lifecycle rule changes: the model has no time and no stops, so it does not
  learn the claim. It was not run in the trial.
- Rows written by the new code carry three extra JSON keys. Old code ignores them.

## Verification

- O1: tests for TFactory, AIFactory and PFactory results, through
  `settle_polled` and through the poll loop; the next stage is dispatched; a
  result settles only after the wait, and a changed listing restarts it.
- Refresh settles nothing.
- Guards: an id two attempts or two rows claim, a TFactory key in two tenants,
  another or no TFactory project, the tenant scope, an event landing during a
  poll, a broken card, a failing settle.
- Writes: nothing is written for a stopped or newer attempt, or when nothing
  changed. The status table compares event and poll. A stale claim sends
  nothing.
- Claim: each sequence state blocks an advance; stop, `run` and a stage action
  are refused during a claim and work after it.
- O2: a late event and a second poll add no upstream call; two `_advance`
  calls from one read send one stage.
- O3: a result dated before the dispatch changes nothing; so do `stuck`,
  `stalled`, `generating` and an `approved` plan.
- O4: an entry without `listed_id` is settled and the next stage stays queued.

---
status: draft
issue: 689
tiers:
  1: "standard - new local rule for the card status, written inside the existing locked update, with a regression check"
  2: "light - one paragraph in one guide"
  3: "light - re-record the card model evidence that card_intake.py makes stale, with its existing gate"
reviewers:
  - agy (plan) # default plan review
  - agy (diff) # a provider other than the implementer
files:
  - plan/2026-12-23-689-refused-stage-blocks.md
  - apps/backend/cfactory/card_intake.py
  - tests/test_card_refused_stage.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: a card with a refused stage stays blocked (CFactory#689)

## Why

Confirmed at 4b5a072 with a transport that answers 503 to the next send.

When a stage cannot be sent, `dispatch_stage` records it as `failed` with no
`dispatched_at` and sets the card `blocked`. The upstream has no task, so the
work item holds no slice for that stage. `card_status_for` reads only the
slices, so it takes the earlier stage's result:

- TEST refused after CODE: the card goes `done`, on the first completion event,
  on a duplicate one, and on the poll (`_polled_status` has the same gap).
- CODE refused after PLAN: the card goes `in_progress` with nothing running.

`apply_status` calls `_advance`, which writes `blocked`, and then overwrites it.

## Proposed outcome

- **O1.** A card whose TFactory stage was refused is `blocked` after the event
  that triggered the send, after a duplicate event, and after polls.
- **O2.** A refused PLAN or CODE stage keeps the card `blocked` on later events.
- **O3.** Sending the refused stage again makes the card move on as before.
- **O4.** A send with no 2xx answer that the upstream did accept is taken up
  when the upstream reports on it; the card does not stay `blocked`.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

- One rule for event and poll, taken from the stage records under the lock: a
  stage that was refused (`failed`, never dispatched) makes the card `blocked`,
  until it is sent again or dropped.
- `card_status_for` gets one more fact, `refused`.

"Dropped" has no operation of its own. Here it means: a later stage was sent
anyway (`plan` refused, then `code` run by hand). That is read from the later
record's `dispatched_at`. It does not count while a later stage is still
`queued` and nothing is `dispatched`: the failed record stops that queued stage
from ever starting, so the card stays `blocked`.

A missing 2xx does not prove a refusal. A timeout, a transport error
(`status_code` 0) or a gateway 502/504 leaves the same record while the
upstream may run the task. So the failed record also stores `tried_at`, the
time just before the send. When the card's work item has a later event from
that stage's service, `_settle` marks the record `dispatched` (with
`dispatched_at = tried_at`) and settles it as usual. An older event on the same
key does not count. Records written before this change have no `tried_at` and
stay `blocked` until sent again. The poll follows dispatched records only, so
only an event can do this.

Unchanged: a stage that failed upstream (it has `dispatched_at`), a stop, the
advance logic, admission of a stage, a card moved by hand between events, and
the model's calls to `card_status_for` (the new argument defaults to False).

The reason is already visible: the record's `detail` ("dispatch failed: HTTP
503") is in the card API and in the stage chip tooltip
(`apps/frontend-web/src/CardParts.tsx:460`). No UI or API change.

Rejected: a check in `apply_status` and another in `_polled_status` (two
rules). Rejected: a new record state. Rejected: holding only on certain HTTP
codes (an upstream that is down gives 0, and the card would show `done` again).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Refused test stage stays blocked on events and polls | `tests/test_card_refused_stage.py -k refused_test` passes | pre-merge |
| O2 Refused plan or code stays blocked | `tests/test_card_refused_stage.py -k earlier` passes | pre-merge |
| O3 Sending again unblocks | `tests/test_card_refused_stage.py -k again` passes | pre-merge |
| O4 A lost answer is taken up, an old report is not | `tests/test_card_refused_stage.py -k "lost_answer or before_the_refused"` passes | pre-merge |

## Steps

Line numbers are at 4b5a072. A tried diff of step 1 exists outside the repo
(`cf689.patch`, test in `cf689-tests/`). This plan is complete without it.

1. `apps/backend/cfactory/card_intake.py` and the new
   `tests/test_card_refused_stage.py`.
   - In `_send`, take `tried_at = datetime.now(UTC).isoformat()` just before
     `execute_action`, and write it on the `failed` record.
   - Above `_settle` add:

     ```python
     def _taken_up(entry: dict[str, Any], stage: Stage, item: WorkItem) -> dict[str, Any]:
         """``entry``, as dispatched when the upstream reports a send it never answered 2xx (#689).

         A lost answer leaves the same record as a refusal; a later report tells them apart.
         """
         tried = entry.get("tried_at")
         if entry.get("status") != FAILED or entry.get("dispatched_at") or not tried:
             return entry
         since = datetime.fromisoformat(tried)
         if any(
             e.service is STAGE_SERVICE[stage] and e.time is not None and e.time > since
             for e in item.timeline
         ):
             return {**entry, "status": DISPATCHED, "dispatched_at": tried}
         return entry
     ```

   - In `_settle`'s loop, after `update = None`: `stored, entry = entry,
     _taken_up(entry, stage, item)`. Write with `if update or entry is not
     stored:` and `_merge_run(entry, update or {})`.
   - Above `card_status_for` add:

     ```python
     def _holds_refused(runs: dict[str, Any]) -> bool:
         """Whether a stage's dispatch was refused and the card still waits on it (#689).

         A refused attempt is ``failed`` with no ``dispatched_at``. A later stage sent
         anyway means a person went past it, unless a queued stage is left with nothing
         running: that one never starts behind a failed stage.
         """
         entries = [_entry(runs, s.value) for s in SEQUENCE]
         states = [e.get("status") for e in entries]
         stalled = QUEUED in states and DISPATCHED not in states
         return any(
             e.get("status") == FAILED
             and not e.get("dispatched_at")
             and (stalled or not any(x.get("dispatched_at") for x in entries[i + 1 :]))
             for i, e in enumerate(entries)
         )
     ```

   - `card_status_for`: new keyword `refused: bool = False`; first line of the
     body `if refused: return "blocked"`; one docstring sentence.
   - `_polled_status` (line 1469): pass `refused=_holds_refused(runs)`. The
     stop check before it stays first.
   - `apply_status` (line 1727): keep `remaining =
     bool(pending_stages(advanced))`; add a local `status_for(runs)` that calls
     `card_status_for(item, remaining=remaining,
     refused=_holds_refused(runs))`. Use `status_for(_runs(advanced))` for the
     early return, and write `status_for(runs)` inside `mutate`, after the stop
     check.
   - Tests, with the `upstream`, `poll`, `_running`, `_planned`, `_af` helpers
     of `tests/test_card_poll_settle.py` and the fixtures of
     `tests/test_card_stage_actions.py`; refuse by setting
     `upstream.status_code = 503`: refused test stage on the first and a second
     event; refused test stage on two polls; refused `plan` and `code`
     (parametrized; for `code`, `test` stays queued behind it); sending `test`
     again gives `in_progress` then `done`; `plan` refused and `code` run by
     hand ends `done`, and stays `blocked` when `test` is still queued; a card
     moved to `done` by hand turns `blocked` on the next event; a later report
     from the refused service (running, completed) is taken up; an older one is
     not.
   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_refused_stage.py tests/test_card_poll_settle.py tests/test_card_stage_actions.py`
   Deps: none
   Traps: `_release_stop` also writes `done`; leave it, a stop owns the status.
   Skills: none
2. `docs/guides/planning-board.md`, section `## Status write-back: the board is
   a live view`, after the paragraph "A finished plan is not a verdict" add:

   ```markdown
   **A refused stage keeps the card `blocked`.** When a stage's send fails, the
   card stays `blocked` on every later event and poll until that stage is sent
   again, or a later stage is sent by hand and nothing is left queued behind it.
   If the factory did accept the send and only its answer was lost, its next
   completion event puts the stage back on track. The reason is in the stage
   record's `detail`.
   ```

   There is no changelog, and no API or OpenAPI change.
   → verify by reading the paragraph against step 1
   Deps: 1
   Skills: none
3. After the code commit run `factory verify run model-cfactory-card-lifecycle`
   and commit `verify/ledger.tsv` and `verify/history.tsv`: the ledger covers
   `card_intake.py`. The model states no rule about a refused send; its rule "a
   failed or stuck stage is `blocked`" agrees with this change, so the model
   files do not change.
   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: three gate tests there fail until this is done.
   `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on plain dev.
   Skills: none

## Tests

On 4b5a072 without the change eight cases fail: test stage on events and on
polls, refused `code`, the queued sequence, the hand move, the two lost-answer
cases and the old report. The refused `plan`, send-again and run-past cases
already pass and guard behaviour. With the change and without
step 3, the card tests and the other tests that use card intake fail only the four model tests named in
step 3. `mypy --strict cfactory/card_intake.py` reports 37 errors before and
after.

## Rollback

Revert the commit. No schema change; a `tried_at` key left on failed stage
records is ignored. Cards already shown `done` with a
refused stage turn `blocked` on their next event; none is rewritten on its own.

## Deviations

## Evidence

## Review triage

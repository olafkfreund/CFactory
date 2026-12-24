---
status: approved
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
  that triggered the send, after a second event, and after polls.
- **O2.** A refused PLAN or CODE stage keeps the card `blocked` on later events.
- **O3.** Sending the refused stage again makes the card move on as before.
- **O4.** A lost answer stops holding the card in one case only: a report of
  that stage's service reaches the card, and no attempt of the stage was ever
  dispatched. Every other lost answer stays `blocked`, with its reason, until
  the stage is sent again, a later stage is sent by hand, or a person moves the
  card.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23:

1. **The rule.** A card is `blocked` when its sequence holds a stage that failed
   and was never dispatched (`failed`, no `dispatched_at`). It stays so until
   the stage is sent again, or a later stage was sent by hand.
2. **One exception, without clocks.** The stage does not hold the card when the
   card's work item has a status of that stage's service, and no attempt of the
   stage (record or `history`) was ever dispatched. The card's status then
   follows the work item, as before this change. The record stays `failed`.
3. **No other guess.** No times are compared. Nothing new is stored. Nothing is
   promoted to `dispatched`.

"A later stage was sent" is read from the later record's `dispatched_at`. It
does not count while a later stage is still `queued` and nothing is
`dispatched`: the failed record stops that queued stage from ever starting.

`card_status_for` gets one more fact, `refused`. Event, poll and stop release
use the same function, `_holds_refused`. Only the event path has the work item.
The poll and the stop release have records only, so they keep the card
`blocked`; the next event applies the exception.

Worker sub-events (`phase="worker"` and `phase="worker_progress"`) set no
service status (`store.py`, `_apply_worker`, `_apply_worker_progress`). So they
are not reports.

A hand move lasts until the card's next event, as before. A poll does not touch
a card with nothing in flight.

While a later stage is refused, a person may run an earlier one by hand. The
card stays `blocked` during that run. That is rule 1.

### Lost answers that stay blocked

- An earlier attempt of the stage was dispatched. The report may be the old one.
- The lost send was the card's first one. The card has no correlation key, so
  no event finds it (as before this change).
- Cards in different or unverifiable repositories share the key. The record has
  no task ids, so the event is nobody's.
- Only a poll sees the run.

### Sending again

Read in the factories' code, not run:

- TFactory `POST /api/specs/ingest` with the same `spec_id` (the card key)
  answers 409, unless the earlier run was stopped
  (`task_control.py`, `create_spec_ingest_workspace`). So a re-send cannot
  unblock a TEST stage that TFactory already holds. The exception does, once
  TFactory reports, if no attempt was dispatched before.
- AIFactory `POST /api/tasks/from-issue` returns the existing task for a known
  issue number (`from_issue.py`, `_find_existing_spec`). A card without an
  issue sends no number and gets a second build.

### Limits

- The exception trusts any report of that service on the key, also one that was
  there before the send or that someone else's run produced. The card then says
  what it said before this change.
- `history` keeps five attempts. After more refused re-sends a dispatched
  attempt drops out of it.
- A record with no `run_id` (old data) is not kept in `history`.
- Under the exception a stage queued behind the lost one still does not start by
  itself. The card shows the work item's status.

Unchanged: a stage that failed upstream (it has `dispatched_at`), a stop, the
advance logic, admission of a stage, and the model's calls to `card_status_for`
(the new argument defaults to False). The reason is already visible: the
record's `detail` ("dispatch failed: HTTP 503") is in the card API and in the
stage chip tooltip (`apps/frontend-web/src/CardParts.tsx:460`). No UI or API
change.

Rejected: a check in `apply_status` and another in `_polled_status` (two rules).
Rejected: a new record state. Rejected: holding only on certain HTTP codes (an
upstream that is down gives 0, and the card would show `done` again). Rejected:
storing the send time and taking up later reports (upstream clocks differ,
missing times are filled with the receipt time, and old or worker events count).

## Done when

All in `tests/test_card_refused_stage.py`, pre-merge.

| Outcome | Proven by |
|---|---|
| O1 Refused test stage stays blocked on events and polls | `-k refused_test` passes |
| O2 Refused plan or code stays blocked | `-k earlier` passes |
| O3 Sending again unblocks | `-k sending_the_refused_stage_again` passes |
| O4 The one exception, and no other | `-k "follows_the_report or second_send or first_stage or several_repositories or worker_sub_event"` passes |

## Steps

Line numbers are at 4b5a072. A tried diff of step 1 exists outside the repo
(`cf689.patch`, test in `cf689-tests/`). This plan is complete without it.

1. `apps/backend/cfactory/card_intake.py` and the new
   `tests/test_card_refused_stage.py`.
   - Above `card_status_for` add:

     ```python
     def _holds_refused(runs: dict[str, Any], item: WorkItem | None = None) -> bool:
         """Whether a stage's dispatch was refused and the card still waits on it (#689).

         A refused attempt is ``failed`` with no ``dispatched_at``. A later stage sent
         anyway means a person went past it, unless a queued stage is left with nothing
         running: that one never starts behind a failed stage.

         A send whose answer was lost looks the same. It is told apart in one case only:
         ``item`` has a status for the stage's service and no attempt of the stage was
         ever dispatched, so the report can be of no earlier attempt.
         """
         entries = [_entry(runs, s.value) for s in SEQUENCE]
         states = [e.get("status") for e in entries]
         stalled = QUEUED in states and DISPATCHED not in states
         return any(
             e.get("status") == FAILED
             and not e.get("dispatched_at")
             and (stalled or not any(x.get("dispatched_at") for x in entries[i + 1 :]))
             and not (item and _reported_unsent(item, stage, e))
             for i, (stage, e) in enumerate(zip(SEQUENCE, entries, strict=True))
         )


     def _reported_unsent(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
         """Whether ``stage``'s service reports on a stage that no attempt ever dispatched."""
         if not getattr(item, STAGE_SERVICE[stage].value).status:
             return False
         # shortcut: history keeps five attempts; keep a flag if a stage is retried more.
         history = entry.get("history") or []
         return not any(isinstance(a, dict) and a.get("dispatched_at") for a in history)
     ```

   - `card_status_for`: new keyword `refused: bool = False`; first lines of the
     body `if refused: return "blocked"`; one docstring sentence.
   - `_polled_status` (line 1469): pass `refused=_holds_refused(runs)`. The stop
     check before it stays first.
   - `_release_stop`, inside `release`, in the `DONE` branch, after `fields` is
     set: `if _holds_refused(runs): fields = {"status": "blocked"}`. A refused
     stop (409) must not close a card that still has a refused stage.
   - `apply_status` (line 1727): replace `remaining = ...` with a local function,
     so the queued stages and the refusal are read from the same records:

     ```python
     def status_for(runs: dict[str, Any]) -> str | None:
         owed = any(_entry(runs, s.value).get("status") in _PENDING for s in SEQUENCE)
         return card_status_for(item, remaining=owed, refused=_holds_refused(runs, item))
     ```

     Use `status_for(_runs(advanced))` for the early return. In `mutate`, after
     the stop check: `fresh = status_for(runs)`; `if fresh is None: return
     None` (a retry may have cleared the refusal and the item has no status);
     then write `fresh`.
   - Tests, 18 cases, with the helpers of `tests/test_card_poll_settle.py` and
     the fixtures of `tests/test_card_stage_actions.py`; refuse with
     `upstream.status_code = 503`. Refused test stage on events and on polls;
     refused `plan` and `code`; sent again; run past, with and without a queued
     stage; hand move; lost answer followed (`running`, `completed`); worker
     sub-event; refused second send; recovered failed run; first stage; shared
     key; refused stop; and two writes that land while an event is handled.
   red: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_refused_stage.py` with only the test file added: 10 fail, 8 pass.
   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_refused_stage.py tests/test_card_poll_settle.py tests/test_card_stage_actions.py`
   Deps: none
   Traps: a stop owns the card status in `apply_status` and `_polled_status`.
   `_release_stop` also writes it and needs the rule.
   Skills: none
2. `docs/guides/planning-board.md`, section `## Status write-back: the board is
   a live view`, after the paragraph "A finished plan is not a verdict" add:

   ```markdown
   **A refused stage keeps the card `blocked`.** When a stage's send fails, the
   card stays `blocked` until that stage is sent again, or a later stage is sent by
   hand and nothing is left queued behind it. Moving the card by hand lasts only
   until its next event. The reason is in the stage record's `detail`.

   A lost answer looks like a refusal. The card follows the factory's report again
   only when no attempt of that stage was ever dispatched and the report reaches
   the card. It does not reach it when the lost send was the card's first one, or
   when cards in different or unverifiable repositories share the key. A poll alone
   does not lift the block.

   Sending again is not always safe when the factory did take the first send:
   TFactory refuses a second send of the same card (HTTP 409) unless that run was
   stopped, and AIFactory returns the existing task for a card with an issue number
   but starts a second build for a card without one.
   ```

   There is no changelog, and no API or OpenAPI change.
   → verify by reading the paragraphs against step 1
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

On the code without the change 10 of the 18 cases fail. The 8 that pass there
pin behaviour that must stay: refused `plan`, sent again, run past, the two
followed lost answers, the recovered run, the first stage, and the retry during
an event.

Each guard was removed alone and a case failed: the service-status check, the
`history` check, the exception, passing `item`, the `dispatched_at` check, the
later-stage check, the queued-stage check, `refused` on events and on polls,
reading `owed` under the lock, the `None` check, and the stop release.

With the change and without step 3, the 45 other test files that use card intake or
events give 1389 passed and 4 failed: the four model tests named in step 3.
`mypy --strict cfactory/card_intake.py` reports 37 errors before and after.

## Rollback

Revert the commit. No schema change and no new stored data. Cards already shown
`done` with a refused stage turn `blocked` on their next event; none is
rewritten on its own.

## Deviations

- Step 1: `_write_runs` also applies the rule, so sending an earlier stage by hand leaves the card
  blocked, as rule 1 says. The plan had not listed that place (found by the diff review).

## Evidence

- 1 red: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_refused_stage.py` on dev → 12 failed, 7 passed
- 1: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/` in four parts → 2433 passed, 1 skipped, 4 failed in test_card_lifecycle_model.py before the evidence of step 3
- 2: docs/guides/planning-board.md
- 3: `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_lifecycle_model.py tests/test_card_refused_stage.py` → 61 passed, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which also fails on dev on this machine)
- O1: tests/test_card_refused_stage.py
- O2: tests/test_card_refused_stage.py
- O3: tests/test_card_refused_stage.py
- O4: tests/test_card_refused_stage.py

## Review triage

- agy-plan r1: 8 findings
- agy-plan r1 F1 [blocker] high plan/2026-12-23-689-refused-stage-blocks.md:94-109 (with apps/backend/cfactory/card_intake.py:1520-1542, 926-933): => fixed (7bca7756c6)
- agy-plan r1 F2 [blocker] high plan/2026-12-23-689-refused-stage-blocks.md:49-51, 94-109 (with apps/backend/cfactory/card_intake.py:854-882, 1673-1696 and apps/backend/cfactory/card_scope.py:57-77 => fixed (7bca7756c6)
- agy-plan r1 F3 [blocker] high plan/2026-12-23-689-refused-stage-blocks.md:94-109 (with apps/backend/cfactory/models.py:341-345 and apps/backend/cfactory/upstream_ws.py:86-90): => fixed (7bca7756c6)
- agy-plan r1 F4 medium plan/2026-12-23-689-refused-stage-blocks.md:105-108 (with apps/backend/cfactory/card_intake.py:1303, 1844-1878 and apps/frontend-web/src/CardParts.tsx:460): => fixed (7bca7756c6)
- agy-plan r1 F5 medium plan/2026-12-23-689-refused-stage-blocks.md:134-138 (with apps/backend/cfactory/card_intake.py:1727-1748): => fixed (7bca7756c6)
- agy-plan r1 F6 medium plan/2026-12-23-689-refused-stage-blocks.md:114-131 (with apps/backend/cfactory/card_intake.py:1645-1667): => fixed (7bca7756c6)
- agy-plan r1 F7 low plan/2026-12-23-689-refused-stage-blocks.md:152 (with apps/backend/cfactory/card_intake.py:1443-1450): => fixed (7bca7756c6)
- agy-plan r1 F8 low plan/2026-12-23-689-refused-stage-blocks.md:45-48, 82-87, 140-150, 187-191: => fixed (7bca7756c6)
- agy-plan r2: 0 findings
- agy-diff r1: 2 findings
- agy-diff r1 F1 medium apps/backend/cfactory/card_intake.py:650-655, 774-791: A card with a refused later stage turns `in_progress` when a person runs an earlier stage by hand. `_send` c => fixed (c3e610b9df)
- agy-diff r1 F2 low tests/test_card_refused_stage.py:75-87: `test_a_refused_earlier_stage_keeps_the_card_blocked[plan]` passes without the change and does not exercise `apply_status` on  => fixed (c3e610b9df)

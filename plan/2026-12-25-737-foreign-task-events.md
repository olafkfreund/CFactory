---
status: approved
issue: 737
tiers:
  1: "standard - local new logic in the card status write-back, with regression tests"
  2: "standard - four existing test files send the id their intake answered"
  3: "light - one guide paragraph"
  4: "light - rerun the existing card model check and record it"
reviewers:
  - agy (plan)   # second provider checks the id comparison and the affected-stage table
  - agy (diff)   # independent check that no legitimate report is now ignored
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_scope.py
  - tests/test_card_foreign_task.py
  - tests/test_card_stage_actions.py
  - tests/test_card_stage_build_branch.py
  - tests/test_card_poll_settle.py
  - tests/test_card_stage_rerun.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - plan/2026-12-25-737-foreign-task-events.md
dependencies: []
---

# Plan: a report from another task does not move a card

CFactory, branch `fix/737-unknown-task-failure` off `dev`. The PR says `Closes #737`, and
states next to it that a factory with no dispatch record on the card still follows any report on the key (see Limits).

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

A card stage records the task id the factory answered (`upstream_id`, `listed_id`). Events are
joined to a card by correlation key, not by that id. So another task on the same key moves the card.

Confirmed on `dev` with #716 merged (3180322) by the new tests (21 of 28 fail on the code before the change):

| Stage and record | Another task's report does today | Guard today |
| --- | --- | --- |
| Plan, sent | nothing | #704 |
| Build, sent | settles it `done` or `failed`; blocks the card, or starts the test | none |
| Test, sent | same, also from another TFactory project | none |
| Build or test, stopping | ends the stop (`stopped`) | none |
| Plan, done or failed | nothing | #715 |
| Test, done | nothing | #716 |
| Build, done | card `blocked` (failure) or `in_progress` (running) | none |
| Build, failed | a foreign success lifts the card out of `blocked` | none |
| Test, failed | the same lift; any foreign event writes `blocked` again over a person's move | none |
| Build or test, stopped and marked ended | a foreign end is written as `ended` | none |
| Test queued behind a finished build | any foreign AIFactory or TFactory event sends the test | none |

Ids were checked against the factories: AIFactory answers and reports `<project>:<spec>`
(`routes/from_issue.py`); TFactory answers `spec_id` and reports its task id, which is the spec id;
PFactory answers and reports the session id.

## Proposed outcome

- **O1.** A report from a task the card did not send does not settle a sent build or test, start the next stage or end a stop.
- **O2.** It does not change the card status on account of a finished (done or failed) build or test.
- **O3.** A stage that was sent with no recorded task id, or has no record, behaves as before.
- **O4.** A task that reported before its id was recorded still settles the card at a later event.
- **O5.** A report that is not the card's does not send a queued test, when it comes from a factory with
  a dispatch record on the card. The build's own report, with a blank id or project too, is never
  ignored (one TFactory case excepted, see Limits).

## Design

One helper, `_other_task(item, stage, entry)`: the stage's slice names a task id that is neither
`upstream_id` nor `listed_id` of the record, or (TFactory, which records `upstream_project`) another
project. It is false when the record holds no id, or the slice none. A blank slice project is
accepted: the list blanks it when two projects hold one id.

A card that shares its key with another claimant sees a slice rebuilt by `card_scope._rebuilt_slice`,
which drops the TFactory project. It now keeps it, or the project check does nothing there (this also
lets #716's done-test check read the project in that view).

`_with_status` replaces the three slice substitutions in `status_for`, so `apply_status` stays inside
the ratchet's statement limit. `_log_ignored` writes one info line when a sent or stopping record
ignores a report, as nothing else shows why.

`_other_task` is used in two places:

1. `_stale` returns true for it. `_settle` then skips the record (sent or stopping), and
   `status_for` in `apply_status` reads a sent stage as `running`.
2. `status_for` shows the record's own result for a `done` or `failed` record.

`_advance` runs on any event, so the two places above do not cover it. `_not_this_cards` decides, for
an AIFactory or TFactory event that settled nothing, that `apply_status` returns before `_advance`
(as #715 does for PFactory), when the event's stage is:

- done or failed, and `_other_task` is true of the event's own ids (a heartbeat leaves the slice's);
- queued, with no `pressed` and no `claimed_at`: the card has sent nothing there, so the report is
  not its own and must not send the stage. With either mark a send may have reached the factory, and
  the report is read as before.

All reports are ignored, not only failures: the issue asks that another task does not move the card,
and a foreign success settles a build and starts its test, which is worse than a foreign failure.

Rejected:

- Filtering events at ingress: the work item must still show every task, and later events re-read the slice.
- Matching only failures: leaves the foreign success above, and needs an extra condition.
- Ignoring a factory with no dispatch record: the card must still follow a verdict from further down
  the pipeline. See Limits.

Not changed: polling (it already matches by listed id), PFactory session lookup, the work item view.

Limits:

- A service with no dispatch record on the card still follows any report on the key. So a foreign
  TFactory failure can still block a card that never asked for a test. Such a report can
  also send a queued stage: a foreign PFactory report on a card with no `plan` record sends the queued
  test of a finished build. The PR says this.
- The store gives a TFactory report with no `project_id` the project of the last report with the same
  task id. So if a same-id task of another project reported first, the card's own report with no
  project is ignored: the two cannot be told apart there. Whether TFactory omits it in practice was
  not checked against a live service. The PR says this.
- A test that one factory started by itself while the card's test is queued does not move the card.
- The work item holds one task per service. A foreign report that lands after the card's own report
  and before the card settled it hides it. Polling then settles it, but `CFACTORY_LIVE_PROGRESS` is
  off by default: the stage then stays `dispatched` until it is stopped or marked ended.
- A task started outside the card (by hand, or one factory handing to another) no longer moves a
  sent stage. That is the point of the issue.

Risk: a factory that reports under another id than it answered would leave the stage `dispatched`
until polled, or with polling off (the default) until stopped or marked ended. The ids above match
in the factories' source; no live service was asked. The log line names a mismatch. The PR says this.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 sent stages are not moved | `tests/test_card_foreign_task.py`: build in flight, test in flight, stop | pre-merge |
| O2 finished stages do not move the status | same file: finished build, failed build, failed test | pre-merge |
| O3 no recorded id, as before | same file: `test_an_attempt_without_a_task_id_behaves_as_before` | pre-merge |
| O4 early finish still settles | same file: `test_a_task_that_finished_before_it_was_recorded_still_settles` | pre-merge |
| O5 queued test, own report | same file: queued test, own report (blank id), blank project, lapsed claim, foreign worker event | pre-merge |

## Steps

Merge order: #716 (on `dev` as 3180322), then #713, then this. Before step 1, bring the branch to the
`dev` that holds both (a normal merge of `origin/dev`). Both are now on `dev`, and so is #730
(eec7163). The trial diff, made on 3180322, applies cleanly on eec7163 and on 35d1f3d (#731). Go by function name.

1. `apps/backend/cfactory/card_intake.py`, `card_scope.py` and new `tests/test_card_foreign_task.py`.

   Add above `_stale` (about line 1944):

   ```python
   def _other_task(item: WorkItem, stage: Stage, entry: dict[str, Any]) -> bool:
       """Whether the stage's slice is about a task this attempt never sent (#737).
       An attempt with no recorded id cannot be told apart, so it is not one."""
       slice_ = getattr(item, STAGE_SERVICE[stage].value)
       reported = getattr(slice_, "task_id", None)
       sent = {entry.get("upstream_id"), entry.get("listed_id")} - {None, ""}
       if not sent or not reported:
           return False
       # Only TFactory records a project; the list blanks it when two projects hold the id.
       project = entry.get("upstream_project")
       return reported not in sent or bool(
           project and slice_.extra.get("project_id") not in (None, "", project)
       )
   ```

   Below `_other_task`:

   ```python
   def _not_this_cards(item: WorkItem, runs: dict[str, Any], event: CompletionEvent) -> bool:
       """#737: whether an AIFactory or TFactory report is from another task than a
       finished stage's, or about a stage the card still waits to send."""
       stage = next((s for s in SEQUENCE if STAGE_SERVICE[s] is event.service), None)
       if stage is None:
           return False
       entry = _entry(runs, stage.value)
       if entry.get("status") == QUEUED:
           # A press or a claim may have reached the factory: that report can be ours.
           return not (entry.get("pressed") or entry.get("claimed_at"))
       if entry.get("status") not in (DONE, FAILED):
           return False
       # The event names the task: a heartbeat leaves the slice's ids standing.
       name = event.service.value
       sent_by = getattr(item, name).model_copy(
           update={"task_id": event.task_id, "extra": {"project_id": event.project_id}}
       )
       return _other_task(item.model_copy(update={name: sent_by}), stage, entry)
   ```

   In `apply_status`, fold #715's PFactory block and the new check into one return (the function is at
   the return limit):

   ```python
       if event is not None:
           if event.service is Service.PFACTORY:
               # (#715 comment and body as today)
               foreign = _foreign_to_finished(view, _entry(_runs(settled), Stage.PLAN.value))
           else:
               foreign = _not_this_cards(item, _runs(settled), event)  # #737: the same
           if foreign and _runs(settled) == _runs(card):
               return None
   ```

   First lines of `_stale`, before the `reran` branch (a re-run that has reported must not then take
   another task's result):

   ```python
       if _other_task(item, stage, entry):
           return True
   ```

   Add above `_stale` too:

   ```python
   def _with_status(item: WorkItem, stage: Stage, status: str | None) -> WorkItem:
       """``item`` with the stage's slice reading ``status``."""
       name = STAGE_SERVICE[stage].value
       slice_ = getattr(item, name).model_copy(update={"status": status})
       return item.model_copy(update={name: slice_})


   def _log_ignored(card_key: str, item: WorkItem, stage: Stage, entry: dict[str, Any]) -> None:
       """Say why a report left an attempt in flight (#737): nothing else shows it."""
       if entry.get("status") in (DISPATCHED, STOPPING) and _other_task(item, stage, entry):
           logger.info(
               "card %s %s: ignored a report from task %s, sent %s",
               sanitize_log(card_key),
               stage.value,
               sanitize_log(getattr(item, STAGE_SERVICE[stage].value).task_id or ""),
               sanitize_log(str(entry.get("upstream_id") or entry.get("listed_id"))),
           )
   ```

   In `_settle.mutate`, call `_log_ignored(card.card_key, item, stage, entry)` before the `continue`
   of the `_stale` check.

   In `apply_status.status_for`, use `_with_status` in the two existing branches, and add after the
   `_other_tasks_test` one:

   ```python
               elif entry.get("status") in (DONE, FAILED) and _other_task(item, stage, entry):
                   # #737: nor does it move a finished stage; the record stands.
                   seen = _with_status(seen, stage, _RECORD_SLICE[entry["status"]])
   ```

   In `card_scope._rebuilt_slice`, before the return:

   ```python
       if service is Service.TFACTORY and event.project_id:
           extra["project_id"] = event.project_id  # #737: it tells two projects' tasks apart
   ```

   The test file (28 cases) reuses the fixtures of `test_card_stage_actions.py` and
   `test_card_poll_settle.py`: a foreign `task-8` report against a sent build (`failed`, `stuck`,
   `completed`), a sent test (other id, other `project_id`), a plan, a done build (`failed`,
   `coding`), a failed build, a stopping build (set in the record), a record with both ids cleared,
   and an own-task report posted while the send is in flight (hook `upstream.calls.append`). Also: a
   re-run that has reported, then a `task-8` failure; a failed test, then a `task-8` `completed`; a
   record with only `listed_id`; a sent test on a key a second card claims, reported by another
   project. And: a queued test behind a result a person took (four foreign reports leave it queued; the
   build's own, with its id or a blank one, sends it); a failed test on a card a person moved; a
   stopped, marked-ended build; an own test report with a blank project. And: a claimed queued test
   whose claim lapsed is still sent by a TFactory report; a foreign `phase: worker` event neither sends
   a queued test nor blocks a failed build's moved card again.
   → verify by the tests below.
   Deps: none
   Traps: `tests` needs `-o "pythonpath=apps/backend tests"`; test events use `project_id`.
   Skills: none

2. Existing tests that sent `task-7` although the intake had answered another id:
   - `test_card_stage_actions.py`: `complete()` gets `task_id: str = "task-7"` (with
     `# noqa: PLR0913`); `test_code_stage_settles_on_aifactory_shaped_completion` passes
     `task_id="proj-1:003-x"`; `_test_dispatched` passes the code entry's `upstream_id`.
   - `test_card_stage_build_branch.py`, `_built`: pass
     `task_id=upstream.overrides[CODE][1].get("task_id", "task-7")`.
   - `test_card_poll_settle.py`, `test_a_polled_status_is_the_one_an_event_leaves`: each event slice
     carries its own record's id, `task if s is settled else f"{task}-{s.value}"`.
   - `test_card_stage_rerun.py`, `_rerunning`: the old run's late failure carries TFactory's id `spec`
     (`_report(client, "ev-late", "failed")`). With `task-7` it would now be ignored as foreign, and
     the re-run tests would pass without reaching `_reported_since`.
   → verify by `pytest tests/test_card_stage_actions.py tests/test_card_stage_build_branch.py tests/test_card_stage_rerun.py tests/test_card_poll_settle.py`
   Deps: 1
   Traps: #713 also edits tests; keep its changes.
   Skills: none

3. `docs/guides/planning-board.md`, after "Only a verdict from further down the pipeline closes a
   card." add:

   > **A sent stage follows only its own task.** When a stage was sent and its record holds the task
   > id, a report from another task of the same factory on the same key does not settle it, start the
   > next stage, end a stop, or change the card's status on account of that stage; neither does the
   > same test id from another TFactory project. This also covers a task you started by hand: the
   > work item shows it, the card does not. If such a task replaced the card's own run and that run will
> not report, stop the stage (and mark it ended if needed), then send it again from the card. While a stage is queued and was never sent, a report
   > from its factory changes nothing and does not send it. A stage with no recorded task id
   > otherwise (no dispatch record, or sent before ids were kept) still follows any report on the key, and a report from a factory with no record on the card can
   > send a queued stage.

   The repository keeps no changelog and no API shape changes, so nothing else is updated.
   → verify by reading the section.
   Deps: 1
   Traps: none
   Skills: none

4. Manager, after the code commit: `factory verify run model-cfactory-card-lifecycle`, and commit
   `verify/ledger.tsv` and `verify/history.tsv`. Until then three `test_card_lifecycle_model.py`
   gate tests report "stale".
   → verify by the run saying "holds" and the gate tests passing.
   Deps: 1, 2
   Traps: do not edit the ledger by hand.
   Skills: none

## Post-merge

None.

## Tests

`pytest -o "pythonpath=apps/backend tests" tests` with a temporary `HOME`: all pass, 1 skipped.
In a copy that is not a full checkout `test_run_refuses_cfactory_from_outside_the_snapshot` fails
on `dev` too.

Code quality, on `card_intake.py` and `card_scope.py`: `ruff check --config standards/ruff.toml`
(the ratchet's config) and the plain `ruff check` and `ruff format --check` pass. The ratchet script
and mypy were not run; CI runs them.

## Rollback

Revert the merge commit. No data or schema changes.

## Deviations

- `status_for` also leaves out the result of a stage the card has not sent yet
  (`_still_waits`). Without it a foreign failure stayed in the shared record and the build's
  next report blocked the card.

## Evidence

- 1 red: `pytest tests/test_card_foreign_task.py` with dev's code → 26 failed, 5 passed
- 1: `pytest tests` in four parts → 2887 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on this computer without the change too)
- 1: `python scripts/ratchet_lint.py --base origin/dev` with ruff and with mypy → passed
- 2: `pytest tests/test_card_stage_rerun.py` → passed, as part of the run above
- 3: eaad8cd
- 4: `factory verify run model-cfactory-card-lifecycle` → holds
- 4: a59d2a0
- O1: `pytest tests/test_card_foreign_task.py` → passed
- O2: `pytest tests/test_card_foreign_task.py` → passed
- O3: `pytest tests/test_card_foreign_task.py` → passed
- O4: `pytest tests/test_card_foreign_task.py` → passed
- O5: `pytest tests/test_card_foreign_task.py` → passed

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 foreign AIFactory/TFactory events still reach _advance => fixed (apps/backend/cfactory/card_intake.py: _not_this_cards returns before _advance for a finished stage and for a queued stage never sent; tests/test_card_foreign_task.py, now with the foreign worker heartbeat and lapsed-claim cases)
- agy-plan r1 F2 step 2 tiered light but edits three test files => fixed (plan/2026-12-25-737-foreign-task-events.md: step 2 is standard, now four test files)
- agy-plan r1 F3 card_key logged without sanitize_log => fixed (apps/backend/cfactory/card_intake.py, _log_ignored)
- agy-plan r1 F4 table omits failed test and marked-ended stop => fixed (plan/2026-12-25-737-foreign-task-events.md: rows added; test_another_task_does_not_end_a_marked_run)
- agy-plan r1 F5 re-run tests now pass through _other_task, not _reported_since => fixed (tests/test_card_stage_rerun.py: _rerunning sends the old failure with task id spec)
- agy-diff r1: 4 findings
- agy-diff r1 F1 [blocker] a foreign failure of a test that still waits blocks the card at the build's next report => fixed (tests/test_card_foreign_task.py::test_a_foreign_failed_test_does_not_block_the_running_build_later)
- agy-diff r1 F2 some of the new tests also pass on dev => rejected: they guard the other rule, that a card's own report still counts; the evidence says how many fail on dev
- agy-diff r1 F3 the test of a failed test sends only a build report => fixed (tests/test_card_foreign_task.py)
- agy-diff r1 F4 the log line does not name the project => rejected: the task ids and the card are enough to find both; nothing depends on the line

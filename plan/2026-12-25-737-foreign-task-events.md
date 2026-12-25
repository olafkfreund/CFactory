---
status: draft
issue: 737
tiers:
  1: "standard - local new logic in the card status write-back, with regression tests"
  2: "light - existing tests send the id their intake answered"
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
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - plan/2026-12-25-737-foreign-task-events.md
dependencies: []
---

# Plan: a report from another task does not move a card

CFactory, branch `fix/737-unknown-task-failure` off `dev`. The PR says `Closes #737`, and
states next to it that a stage the card has not sent still follows any report on the key (see Limits).

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

A card stage records the task id the factory answered (`upstream_id`, `listed_id`). Events are
joined to a card by correlation key, not by that id. So another task on the same key moves the card.

Confirmed on `dev` with #716 merged (3180322) by the new tests (13 of 16 fail on `dev` at 35d1f3d):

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

Ids were checked against the factories: AIFactory answers and reports `<project>:<spec>`
(`routes/from_issue.py`); TFactory answers `spec_id` and reports its task id, which is the spec id;
PFactory answers and reports the session id.

## Proposed outcome

- **O1.** A report from a task the card did not send does not settle a sent build or test, start the next stage or end a stop.
- **O2.** It does not change the card status on account of a finished (done or failed) build or test.
- **O3.** A stage with no recorded task id behaves as before.
- **O4.** A task that reported before its id was recorded still settles the card at a later event.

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

It is used in two places:

1. `_stale` returns true for it. `_settle` then skips the record (sent or stopping), and
   `status_for` in `apply_status` reads a sent stage as `running`.
2. `status_for` shows the record's own result for a `done` or `failed` record.

All reports are ignored, not only failures: the issue asks that another task does not move the card,
and a foreign success settles a build and starts its test, which is worse than a foreign failure.

Rejected:

- Filtering events at ingress: the work item must still show every task, and later events re-read the slice.
- Matching only failures: leaves the foreign success above, and needs an extra condition.
- Guarding stages never sent (queued, or no record): there is no id to compare with. See Limits.

Not changed: polling (it already matches by listed id), PFactory session lookup, the work item view.

Limits:

- A stage not sent yet, or a service the card never sent to, still follows any report on the key.
  So a foreign failure can still block a card whose test is queued, or has no record.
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
           project and slice_.extra.get("project_id") not in (None, project)
       )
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
               card_key,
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

   The test file (16 cases) reuses the fixtures of `test_card_stage_actions.py` and
   `test_card_poll_settle.py`: a foreign `task-8` report against a sent build (`failed`, `stuck`,
   `completed`), a sent test (other id, other `project_id`), a plan, a done build (`failed`,
   `coding`), a failed build, a stopping build (set in the record), a record with both ids cleared,
   and an own-task report posted while the send is in flight (hook `upstream.calls.append`). Also: a
   re-run that has reported, then a `task-8` failure; a failed test, then a `task-8` `completed`; a
   record with only `listed_id`; a sent test on a key a second card claims, reported by another
   project.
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
> not report, stop the stage (and mark it ended if needed), then send it again from the card. A stage with no recorded task id (not sent yet, or sent
   > before ids were kept) still follows any report on the key.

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

None yet.

## Evidence

Trial, 2026-12-25 (not committed). On a copy of `dev` eec7163 with the diff: 2824 passed, 1 skipped,
5 failed. The five are the three "stale" gate tests of step 4 and two that need a git checkout
(`test_run_refuses_cfactory_from_outside_the_snapshot`,
`test_the_prompts_this_service_actually_ships_would_trigger_a_deploy`). Without the fix, 13 of the
16 new tests fail. With the guard moved below the `reran` branch, the re-run test fails.

Recheck on `dev` 35d1f3d with the diff, `tests/test_card_*.py`: 627 passed, 4 failed (the three
"stale" gate tests and `test_run_refuses_cfactory_from_outside_the_snapshot`). Without the fix, 13
of the 16 new tests fail.

## Review triage

| Finding | Result |
|---|---|
| Project guard did nothing in a scoped view | held; fixed in `card_scope`, with a test |
| `apply_status` over the ratchet's statement limit | held on current `dev`; fixed with `_with_status` |
| No test for the guard before `reran`, failed test, `listed_id` | held; three tests added |
| Limits overstated polling | held; wording fixed |
| Ignored report left no trace | held; one info line |
| Guide lacked the way out for a replaced run | held; one sentence |
| Test file has 16 cases, not 17 | held; counts fixed |
| A card with an unsent test is still blocked by a foreign failure | held; kept (no id to compare), stated in the PR body |

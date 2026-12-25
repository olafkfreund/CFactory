---
status: approved
issue: 672
tiers:
  1: "standard - local new logic with regression tests: which id goes to TFactory"
  2: "standard - stores one field on the test stage and uses it on stop"
  3: "standard - keeps the project on the TFactory slice across poll and event"
  4: "light - two generated contract files, checked by the contract gate test"
  5: "light - records the model check the ledger gate asks for"
reviewers:
  - agy (plan) # default plan review; decided by the manager under the owner's delegation of 2026-12-23
  - agy (diff) # agy implements no step of this plan
files:
  - plan/2026-12-23-672-tfactory-task-project.md
  - apps/backend/cfactory/actions.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/adapters/base.py
  - apps/backend/cfactory/adapters/tfactory.py
  - apps/backend/cfactory/store.py
  - apps/backend/cfactory/upstream_ws.py
  - apps/backend/cfactory/models.py
  - openapi.yaml
  - apps/frontend-web/src/api-contract.json
  - tests/test_tfactory_task_ref.py
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: name the project on recover, remove and stop of a TFactory task (CFactory#672)

## Why

CFactory addresses a TFactory task by its bare spec id. TFactory then has to
guess the project, or refuses.

- Remove and ingest-planner stop: with the same spec id in two projects
  TFactory answers 409. A repeated remove can hit the other project's task
  once the first one is gone (TFactory #1844).
- Recover: TFactory answers 400, it wants `project_id:spec_id`.
- Stop of a task TFactory runs itself: it keys those by `project_id:spec_id`,
  so a bare id misses them.

What the project alone does **not** fix (TFactory origin/dev, read, not run):

- Recover of an ingested task. `recover_task` looks only under the project's
  `.tfactory/specs`. Ingested specs live under `workspaces/<pid>/specs`, so the
  answer becomes 404 instead of 400.
- Stop of a running verify Job. Ingest runs are not in
  `agent_service.running_tasks`. Stop goes to the planner path, which already
  resolves a bare id. There the project only removes the 409.

TFactory already tells CFactory the project in three places: the intake answer
(`workspace_project_id`), each row of `/api/tfactory/tasks` (`project_id`) and
the completion event (`project_id`). CFactory drops all three.

## Proposed outcome

- **O1.** When CFactory knows the project of a TFactory task, recover, remove
  and stage stop name it. Approve and reject are unchanged. This does not by
  itself make recover of an ingested task work, or stop a running verify Job.
- **O2.** The rest exists as follow-up issues: the TFactory gaps above, and
  AIFactory's reads by bare id.

## Design

Approve and reject keep the bare id on purpose. TFactory refuses create-pr and
merge for a bare id (200 `success:false`). With `project_id:spec_id` it would
push, open a PR and merge any task that has a spec and worktree on the project
side, and `_review_target` picks every non-terminal status, not only review.
That new write is not part of #672. Reject has no TFactory route at all
(`apply-correction`), with any id form.

`task_ref(task_id, project_id)` in `actions.py` returns `project_id:task_id`,
or `task_id` unchanged when the project is unknown or the id already has a `:`.

The project is kept where the id is kept:

- Work item: `tfactory.extra["project_id"]`, the same slice map `project_slug`
  uses.
- Card test stage: `upstream_project` in the stage run. `upstream_id` keeps its
  meaning. The intake answer names this very task, so no ambiguity rule applies.

Decided by the manager on the owner's pre-approval of 2026-12-23: each work
item keeps the project of its own task, so its actions reach its own task. A
spec id shared by two work items changes nothing. The project is left out only
when two projects collide on the same work item (same correlation key and same
task id), or when a row carries no project. In a collision, a row with no
project counts as a different one.

Only a non-empty string is a project. Anything else is treated as absent. An
event with such a value is still accepted.

So a poll is the authority on the stored project: it sets it, changes it or
drops it. A write that only changes the project keeps `updated_at`, so the
stall clock does not restart, and keeps what events put in `extra`. A
replacement TFactory task (other task id) is written and restarts the clock.

When the project is unknown the call is the same as today.

#675 also changes `_relay_stop` and merges first. It adds a 409 branch after
`execute_action`. This plan changes only the lines before that call. Keep the
two edits apart.

Rejected:

- Store `project_id:spec_id` as the task id. It breaks event matching and the
  test-plan reads.
- Ask TFactory for the project before each action. One more call, and the same
  guess when two projects match.

Limits and risks:

- Two projects on the same correlation key and spec id: the work item stays
  bare, so TFactory answers 409 as today. After one task is removed, a bare id
  resolves to the other. #1844's case is therefore not closed for this shape.
  This is the case when both rows carry the same correlation key, or none.
- A row whose listing has no project drops a project an event had set.
- An event sets its own project again until the next poll drops it.
- Two live tasks on one key with no creation time, the same status and phase:
  each poll now writes both, so the clock keeps restarting and that row does
  not show as stalled. TFactory rows normally carry a creation time, and then
  only the newest is written. Accepted.
- The check sees only the primary key's listing.
- A wrong project would act on another task. It only ever comes from TFactory
  (same trust as `task_id`), and is not carried to a new task id.
- Stage runs dispatched before this change have no project. Rows get one on the
  next poll or event.
- TFactory approve and reject do not work today and still do not (read on
  TFactory origin/dev, not run).

Not in scope: CFactory's test-plan and status reads (`adapters/tfactory.py`)
still use the bare id. They change nothing in TFactory.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 actions name the project | `tests/test_tfactory_task_ref.py` | pre-merge |
| O2 follow-ups exist | TFactory and AIFactory issue links posted on #672 | post-merge |

## Steps

Start from a branch that has #675. Both plans record the card lifecycle model,
so step 5 runs on top of it.

1. `apps/backend/cfactory/actions.py`: add `task_ref` above `_review_target`
   (line 146). `_delete_target` returns
   `task_ref(slice_.task_id, slice_.extra.get("project_id"))`.
   `propose_recover` wraps its `task_id` the same way, after the PFactory
   branch, with the slice of `service`. Only the TFactory slice ever gets that
   key. `_review_target` is not changed: approve and reject share it.
   Check: the recover, delete, approve and reject tests.
   Deps: 3 (for the tests to pass)
   Trap: PFactory and AIFactory ids must not change.
2. `apps/backend/cfactory/card_intake.py`: in `_send`, only when
   `action.target_service` is TFactory (the test stage) and `body` is a dict,
   read `workspace_project_id` or `workspaceProjectId`. Store it as
   `"upstream_project"` in the stage record, beside `upstream_id`, when it is a
   non-empty string, else `None`. Do not use `body["project_id"]`, which is
   AIFactory's id. In `_relay_stop` build the path from
   `task_ref(str(upstream_id), entry.get("upstream_project"))`, keeping
   `quote(..., safe=":")`. Touch nothing from `execute_action` down (#675).
   Add `task_ref` to the existing import from `.actions`. Check: the stage stop
   tests.
   Deps: 1
3. Keep the project on the TFactory slice. Check: the other tests.
   - `adapters/base.py`: `AdapterItem.project_id`; `to_state` writes it to
     `extra["project_id"]` like `project_slug`.
   - `adapters/tfactory.py`: `_normalize` sets it from
     `first(row, "project_id", "projectId")`, only a non-empty string. Override
     `list_items`: group by `(correlation_key, task_id)`. When a group holds
     more than one value (no project counts), set `project_id = None` on all
     of the group.
   - `models.py`: `CompletionEvent.project_id: str | None = None`, with a
     `mode="before"` field validator that turns anything but a non-empty string
     into `None`.
   - `upstream_ws.py`, `parse_upstream_message`: pass `project_id` from
     `first(data, "project_id", "projectId", "payload.project_id",
     "payload.projectId")`. This parser builds the event field by field and
     would drop it. The validator drops a bad value.
   - `store.py`, `upsert_from_event`: after `_attach_access_verification`, for
     a TFactory event whose slice `task_id` equals the event's, set
     `extra["project_id"]` from the event, else from `prev` when
     `prev["task_id"]` is the same.
   - `store.py`, `upsert_snapshot`: for TFactory with the same `task_id`,
     `status` and `phase`, merge the stored `extra` (without `project_id`)
     under the new one. Today nothing is written in that case, so this keeps
     the event annotations. Write the row when only the project differs, with
     `flag_modified(row, "updated_at")` (as `_record` does).
   - `store.py`, `upsert_snapshot`: a TFactory poll with another `task_id` is
     never `unchanged`, so it is written and moves `updated_at`. The
     `superseded` rule stays as it is. AIFactory and PFactory are not changed.
   Deps: none
4. `openapi.yaml`: add `project_id: { type: string, nullable: true }` to
   `CompletionEvent`. Regenerate `apps/frontend-web/src/api-contract.json` with
   `python scripts/dump_api_contract.py` (timeline entries gain
   `"project_id": null`). Check: `tests/test_api_contract_gate.py`, and
   `apiContract.test.ts` in CI.
   Deps: 3
5. `card_intake.py` and `models.py` are covered by
   `model-cfactory-card-lifecycle` in `verify/ledger.tsv`, so the ledger goes
   stale. After the code commit run
   `factory verify run model-cfactory-card-lifecycle` and commit
   `verify/ledger.tsv` and `verify/history.tsv`, as commit 1b614c8 did. The
   checker held on the first trial (49 states, 833 attempts). Check:
   `tests/test_card_lifecycle_model.py`.
   Deps: 1, 2, 3, 4

## Tests

New `tests/test_tfactory_task_ref.py` (21 cases):

- polled row: recover and delete name the project; approve and reject keep the
  bare id; an id with a `:` is left alone; no project keeps the bare id;
- two work items with one spec id: each names its own project;
- two projects, or a project and none, on one work item: bare;
- a replacement task names its own project and restarts the stall clock;
- a project that is not a non-empty string is ignored, and the event is not
  refused (4 values);
- live message, snake and camel case;
- a stored row gains the project, keeps event data and the stall clock; an
  event project is kept for the same task only;
- card stage stop: snake case, camel case, and a number (bare).

On the old code 13 fail and 8 pass. The 8 are guards for behaviour that must
not change: approve, reject and the bare-id cases.

Run `pytest tests/test_tfactory_task_ref.py tests/test_actions.py
tests/test_card_stage_actions.py tests/test_adapters.py
tests/test_api_contract_gate.py tests/test_upstream_ws.py
tests/test_visibility.py` with `-o pythonpath=apps/backend` (341 passed on the
trial, without #675), then the whole suite in CI.

Trial before the review fixes, whole suite without `.git`: 2189 passed, 1 skipped, 5 failed. Two of
the five also fail on the old code (they need git). Three are the stale ledger
that step 5 records.

## Post-merge

The manager opens and links on #672:

1. TFactory: recover has no workspace fallback for ingested specs, and a
   dispatched verify Job cannot be stopped. Approve of an ingested spec finds
   no task, and there is no reject (`apply-correction`) route. CFactory should
   send the project on approve only once TFactory says which statuses may be
   merged.
2. AIFactory: its TFactory client reads a test task and its verdicts by bare id.

## Rollback

Revert the commit. No migration; the extra JSON keys are ignored by old code.

## Deviations

## Evidence

- 1 red: `pytest -o pythonpath="apps/backend tests" tests/test_tfactory_task_ref.py` on the old code → 13 failed, 8 passed
- 1: `pytest -o pythonpath="apps/backend tests" tests/test_tfactory_task_ref.py` → 21 passed
- 2: `pytest -o pythonpath="apps/backend tests" tests/test_card_stage_actions.py` → passed, in the whole-suite run
- 3: `pytest -o pythonpath="apps/backend tests"` over the whole suite, in six parts → 2215 passed, 1 skipped, 5 failed: three were the ledger record that step 5 renews, one fails in this environment on plain dev too, one (test_notes_publication_runs_in_threadpool) failed under load and passed three times alone
- 4: `python scripts/dump_api_contract.py --check` → up to date
- 5: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest -o pythonpath="apps/backend tests" tests/test_tfactory_task_ref.py` → 21 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 a spec id shared by two projects dropped the project of both work items => fixed (503f1dbd88)
- agy-plan r1 F2 a replacement task did not restart the stall clock => fixed (503f1dbd88)
- agy-plan r1 F3 the stored project was not limited to the TFactory test stage => fixed (503f1dbd88)
- agy-plan r1 F4 a project that is not a string refused the event => fixed (503f1dbd88)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the collision test would pass without the rule for a row with no project => fixed (tests/test_tfactory_task_ref.py)

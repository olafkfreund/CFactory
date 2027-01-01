---
status: approved
issue: 778
spec: spec/2027-01-01-778-resume-failed-build.md
tiers:
  1: "heavy — decides between resuming and paying for a new build; concurrency"
  2: "heavy — a wrong settle rule fails or finishes a live build"
  3: "heavy — a failed build may now be finished by a later report"
reviewers:
  - codex (diff)
files:
  - verify/ledger.tsv
  - verify/history.tsv
  - plan/2027-01-01-778-resume-failed-build.md
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_scope.py
  - apps/backend/cfactory/adapters/aifactory.py
  - tests/test_card_stage_resume.py
  - apps/backend/cfactory/upstream_ws.py
  - tests/test_tfactory_outcome.py
  - tests/test_card_stage_actions.py
  - tests/test_card_stage_rerun.py
  - tests/test_card_stage_build_branch.py
dependencies: []
---

# Plan: Run on a failed card resumes the build (#778)

Decisions (from the spec): the rule lives in `card_intake._send`, code stage
only. The newest code attempt with an `upstream_id` (entry or `history`) is
resumed when it ended `failed` or `stopped`, same repository and AIFactory
project, no different agent asked, and the plan was not dispatched after it.
`GET /api/tasks/{id}` before the claim: 200 resume, 404 send again with the
contract as today, anything else refuse and send nothing. Resume is one
`POST /api/tasks/{id}/recover {"targetStatus":"backlog","autoRestart":true}`
after the claim. No AIFactory change.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 recover and restart, no second task | test_card_stage_resume.py | pre-merge |
| O2 gone task is sent with the plan | same | pre-merge |
| O3 never from card text when planned | same | pre-merge |
| O4 one build from two presses | same | pre-merge |
| O5 unknown means nothing sent | same | pre-merge |

## Steps

1. `card_intake.py:1130-1316` (`_send`) and `:938-1031`: helper
   `_resumable(card, entry, repository_id, project_id, agent)`; the lookup next
   to `_with_contract` (a resume needs no contract); the recover action in
   `_relay_dispatch`; map the answers per the spec table, including 409 +
   `/running` true. The record keeps `upstream_id`, `listed_id`, `ref`,
   `upstream_project`, `hands_over`, and gets `resumed: True`. A refusal before
   sending keeps `upstream_id` reachable in `history`.
   → verify by `pytest tests/test_card_stage_resume.py` (red first)
   Deps: none
   Traps: no upstream call between the claim and the one write; keep
   `_send_window_over`; `dispatch_card` also passes through here; `task_id` goes
   into a URL path (quote it, `is_safe_endpoint`).
   Skills: none
2. `card_intake.py:2329-2335` and `:2885`: treat `resumed` like `reran` for
   `_stale` and `_settle_by_run`, without the re-run note.
   → verify by the settle tests in the same file: event and poll
   Deps: 1
   Traps: `adopted` must not be reused (`_unnamed` would apply).
   Skills: none

3. AIFactory#2666, spec section 6 a-c (added at the manager's request):
   `adapters/aifactory.py` maps `branch_push_failed` and `qa_rejected` to
   `failed`; the code stage shows `halt_reason`; a failed code stage accepts a
   newer `completed` of the same task, and an older one changes neither the
   stage nor the card. → verify by the tests in the same file (red first)
   Deps: 2
   Traps: only the same `upstream_id`, never an untimed report.
   Skills: none

## Tests

`PYTHONPATH=apps/backend pytest tests/test_card_stage_resume.py
tests/test_card_stage_actions.py tests/test_card_stage_claim.py
tests/test_card_stage_rerun.py tests/test_card_poll_settle.py` (temp HOME), ruff
and the per-file ratchet.

## Known limits

- A card whose build failed before this change has no failure time, so a later
  `completed` does not finish it. Run it again.

## Rollback

Revert the commit. A `resumed` key left on a record is ignored.

## Deviations

- `start_sequence` also applies the rule: Run on a card that was **never
  planned** and whose build can be resumed does not add the plan stage. Without
  this, Run planned first, the new plan counted as "planned again", and the card
  was built a second time (O1 not met for Run on low and medium cards).
- A failed or refused resume keeps `upstream_id`, `listed_id`, `ref` and
  `sent_at` on the new record, so the task is not lost after five presses
  (`history` keeps five).
- A task to resume is an `upstream_id` of the form `project:spec`, the only form
  recover accepts.
- Step 3 is not in spec/2027-01-01-778; it comes from AIFactory#2666's spec.
- Review round 1: `card_scope.py` takes `resumed` as a cut-off; the newest
  attempt that reached AIFactory is chosen before its id is checked; a lookup or
  restart answer must say success; Run plans as usual when the task is gone; a
  resume keeps the task's agent.

- Review round 2 also covers #779 (same pull request). A `completed` TFactory
  event without a verdict no longer settles a test, so the shared test events
  now carry `outcome: success`, as TFactory's do.

## Evidence

- 1: `pytest tests/test_card_stage_resume.py tests/test_card_stage_actions.py tests/test_card_stage_claim.py tests/test_card_stage_rerun.py tests/test_card_poll_settle.py` → 279 passed
- 1 red: test_card_stage_resume.py before the code → 15 failed, 3 passed
- 2: same run, settle by event and by listed result → passed
- 2 red: the file without the `resumed` settle rule → 2 failed, 20 passed
- O1: failed and stopped builds are recovered, one from-issue call → passed
- O2: gone task (404) is sent with the contract → passed
- O3: contract not given → nothing sent → passed
- O4: two presses from one read, and a press during the send → one recover
- O5: lookup answers 500, 401, 502 → nothing sent, task id kept
- Wider run: 1100 passed, 6 failed (model tests, factory-cli not visible to
  `python -I`). With factory-cli installed: 3 fail, card model evidence stale
  until it is recorded on a commit.
- `scripts/model_check_cfactory_card.py` on this code, not recorded → exit 0
- 3: `pytest tests/test_card_stage_resume.py` → 37 passed
- 3 red: the round 1 and step 3 tests before the code → 13 failed, 24 passed
- ruff and format clean; per-file ratchet: no new violations
- Round 2 red: test_card_stage_resume.py and test_tfactory_outcome.py → 5 failed, 100 passed

## Review triage

- codex-diff r1 F1 a 200 with `success:false` authorised a recover => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F2 an older id won over a newer attempt => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F3 Run skipped the plan for a task that is gone => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F5 an unclear restart answer counted => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r1 F6 old reports claimed by the resumed run => fixed (apps/backend/cfactory/card_scope.py)
- codex-diff r1 F7 a same-agent resume lost the agent => fixed (apps/backend/cfactory/card_intake.py)

codex-diff r2: 7 findings

- codex-diff r2 F1 a `triaged` message without outcome made the card Done => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r2 F2 a relayed report without a time lost `untimed` => fixed (apps/backend/cfactory/upstream_ws.py)
- codex-diff r2 F3 Done pressed while a retry started was accepted => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r2 F4 a newer failure did not move `verdict_at` => fixed (apps/backend/cfactory/card_intake.py)
- codex-diff r2 F5 card model evidence => the manager records it after the last edit (verify/ledger.tsv)
- codex-diff r2 F6 cards that failed before the upgrade have no failure time => rejected: limit
- codex-diff r2 F7 a resumed build ignored reports naming its project => fixed (apps/backend/cfactory/card_intake.py)

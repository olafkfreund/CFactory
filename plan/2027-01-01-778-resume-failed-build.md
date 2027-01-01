---
status: approved
issue: 778
spec: spec/2027-01-01-778-resume-failed-build.md
tiers:
  1: "heavy — decides between resuming and paying for a new build; concurrency"
  2: "heavy — a wrong settle rule fails or finishes a live build"
reviewers:
  - codex (diff)
files:
  - plan/2027-01-01-778-resume-failed-build.md
  - apps/backend/cfactory/card_intake.py
  - tests/test_card_stage_resume.py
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

## Tests

`PYTHONPATH=apps/backend pytest tests/test_card_stage_resume.py
tests/test_card_stage_actions.py tests/test_card_stage_claim.py
tests/test_card_stage_rerun.py tests/test_card_poll_settle.py` (temp HOME), ruff
and the per-file ratchet.

## Rollback

Revert the commit. A `resumed` key left on a record is ignored.

## Deviations

None yet.

## Evidence

## Review triage

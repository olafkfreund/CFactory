---
status: draft
issue: 717
intent: intent/2026-12-25-717-test-built-branch.md
---

# Spec: send the build's branch with the test, as `ref`

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

One place, `_relay_dispatch` in `card_intake.py`, which every test send goes
through.

1. A code run counts as sent when the card's code entry has `dispatched_at` or
   `upstream_id`. Otherwise the payload is unchanged.
2. Branch: `aifactory/<part of upstream_id after ':'>`. The part before the
   ':' is AIFactory's project id.
3. No `upstream_id`, or its project differs from the test payload's
   `project_id` (spec ids repeat across projects), or the code entry's
   `repository_id` differs from the test's: send nothing. The test attempt is `failed`, the card `blocked`, and
   the detail says the branch is unknown.
4. Otherwise add `ref` to the payload and record it on the test entry. TFactory
   fetches it as it would a `source_branch`, and pushes nothing.
5. A 409 is answered by Recover only when the earlier attempt recorded the same
   `ref`.

The branch is not checked before the send. TFactory's fetch is the check: a
missing branch is not run or a refusal, never a default-branch verdict.

## Alternatives rejected

- Ask AIFactory's `GET /api/tasks/{id}` at test time: it derives the same name
  and adds a call that can fail.
- Send `source_branch`: a card test would then push TFactory's tests to the
  build branch or open PR, and a first registration would keep one card's branch
  as the project's clone branch, which breaks re-clones once it is deleted. If
  the push is wanted, it is a separate decision for the owner.
- Send a commit as `ref`: AIFactory reports no commit to CFactory.
- Send `pr_number`: no PR exists when the event is sent.
- Fall back to the default branch when unknown: that is the fault.

## Risks

- The branch name is AIFactory's convention, not a field it sends. A wrong name
  is not fetched, so it fails visibly. Adopted-PR builds use another name; cards
  do not create them.
- On a backend that pushes after the event, the automatic sequence can reach
  TFactory before the branch does. The run is not run, never a wrong verdict.
  TFactory has made the task by then, so the next Test is refused until that
  task is deleted in TFactory.
- TFactory answers such an ingest with success and `status: failed`. CFactory
  reads only the HTTP status, so the card shows `dispatched`; reading the
  outcome is #716.
- After the pull request is merged and its branch deleted, a card's test is not
  run. Today it verifies the default branch, which by then holds the build. The
  operator starts it in TFactory instead.
- Without `source_branch` TFactory's planner gets no list of changed symbols.
  Card tests get none today either.
- A TFactory older than #1404 (before v0.10.0) does not know `ref` and would
  ignore it.

## Follow-ups (not in this change)

- AIFactory: push before the terminal completion event on every backend, with
  or without a PR endgame, and put the branch, commit and, when there is one,
  the PR and its merged state on it. That lifts the two limits above.
- TFactory: accept the expected `source_sha` on ingest and verify that commit.
- AIFactory's intake also hands its build to TFactory by default
  (`auto_handover_tfactory`), so a card's test is a second paid verification.

## Verification

- O1-O4: `tests/test_card_stage_build_branch.py`, mock upstreams.
- The recorded model `model-cfactory-card-lifecycle` is rerun.
- No live or paid run.

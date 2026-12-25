---
status: approved
issue: 717
author: olafkfreund
---

# Intent: a card's test stage verifies the code its card built

## Problem

#717 is true on `dev` (770361c). `prepare_stage` sends TFactory `project_id`,
`spec_id` (the card key), `spec_text`, `git_url` and `repo`. It sends neither
`source_branch` nor `ref`, so TFactory verifies the default branch. The build is
not merged, so it is not there. On the old code the new tests find no branch in
the ingest.

Read at `origin/dev` (AIFactory d0d1580c, TFactory c683f04d):

- AIFactory's completion event (`services/completion.py`,
  `build_completion_event`) carries no branch, no `source_sha`, no PR number
  and no PR URL. CFactory's `CompletionEvent.source_sha` is never filled by it.
- The branch is `aifactory/<spec id>`. CFactory already stores
  `<project>:<spec>` on the card's code attempt (`upstream_id`).
- Push timing depends on the build backend. A Job with a packed workspace
  pushes before it exits, so before the event (`cli/main.py`,
  `maybe_push_workspace_branch`). Otherwise the branch is pushed after the
  event, by AIFactory's own TFactory hand-off or its PR endgame.
- TFactory `/api/specs/ingest` accepts `source_branch` or `ref` (not both),
  `pr_number`, `git_url` and `repo`. It has no `source_sha`. A ref it cannot
  fetch ends the run as not run; it does not fall back to the default branch.
- The two fields differ. With `source_branch`, TFactory also commits its tests
  and pushes them to that branch (`triager.py`; factory-gitops sets
  `TFACTORY_TRIAGER_GIT_WRITE=1`), and on self-registration keeps it as the
  project's clone branch (`specs.py`). `ref` only reads.

## Proposed outcome

- **O1.** A test of a card whose code stage CFactory sent names that build's
  branch, on every path: sequence, button, MCP tool, queued attempt.
- **O2.** When that branch cannot be derived, nothing is sent and the card says
  why.
- **O3.** A re-run (TFactory Recover) never repeats a test that did not name
  this build's branch.
- **O4.** A code record with no sent attempt is sent as before. The product
  writes no such done record (a card with no completed build is refused a test);
  only hand-written records have one.

## Affected

Card users; `card_intake.py`; the planning board guide.

## Constraints

CFactory only. No new setting, dependency or table. Mock upstreams only. A card
test stays read-only on the repository, as today.

## Open questions

None open. Settled: the branch is derived from the task id rather than waited
for on the event, because AIFactory sends none. Changing AIFactory and TFactory
is follow-up work, listed in the spec.

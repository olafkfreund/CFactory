---
status: approved
issue: 730
tiers:
  1: "standard - local form logic with a regression test that fails on the old code"
  2: "light - three guide sentences"
reviewers:
  - agy (plan)   # outside check of the changed-fields rule before approval
  - agy (diff)   # independent check of the diff against this plan
files:
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/projectMounted.test.tsx
  - docs/guides/planning-board.md
  - plan/2026-12-25-730-card-form-changed-fields.md
dependencies: []
---

# Plan: saving the card form sends only changed fields (#730)

## Why

Saving the Backlog edit form can put back an older status.
`save()` in `apps/frontend-web/src/BacklogView.tsx` sends title, acceptance
criteria, status, tier, assignee, milestone and priority from the draft taken
when the form was opened. A status that changed in the meantime is overwritten.
The repository has the same fault: the draft target is compared with the live
card, so a card moved to another repository while the form is open is moved back.

The backend is not at fault. `PATCH /api/cards/{card_key}` already applies only
the fields present in the body (`card_ops.update_card`,
`model_dump(exclude_unset=True)`). `CardForm` is used only by the Backlog view;
the other card controls already send single fields.

## Proposed outcome

- **O1.** A save sends only the fields the person changed, so a field that moved
  while the form was open is kept.
- **O2.** Saving an unchanged form sends no request.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Keep the form as it was opened (the draft and the repository id). On save,
  build the field object for both the opened and the current draft with one
  helper and send only the keys that differ. Both sides are normalised the same
  way (trim, one criterion per line), so untouched text is not rewritten.
- `repository_id` is compared with the repository id seen at open, not with the
  live card. The rule that a tracked card never sends it stays.
- No difference: close the form and send nothing. The server refuses an empty
  PATCH with 422, and a full one can sync the issue or run intake.
- If the person and something else changed the same field, the person's save
  wins. Create is unchanged.

Rejected:

- A version column or `If-Match`, refusing a stale save: needs a new column or
  header and server changes; the issue allows either fix.
- Comparing with the live card: a field the person did not touch would differ
  from the newer value and be sent again, which is the bug.

Risk: an unchanged save used to run the server hooks, and no longer does. It
retried a failed GitHub sync (including a failed issue create). A real field
edit still does that, and so does the card sync endpoint (MCP
`cfactory_sync_card_github`). A normal failed dispatch leaves the card
`blocked`; moving it back to `ready` is a changed field and is sent. Any real
edit on a `ready` card still runs intake.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 only changed fields are sent | test "saves only what the person changed when the card moved while the form was open" | pre-merge |
| O1 a tracked card never sends its repository | test "does not send the repository when the card gained an issue while the form was open" | pre-merge |
| O2 unchanged form sends nothing | test "sends nothing when the edit form is saved unchanged" | pre-merge |

## Steps

1. `apps/frontend-web/src/BacklogView.tsx` and `projectMounted.test.tsx`.
   - Import `type CardPatch` from `./api`.
   - Next to `nullable`, add `fieldsOf(draft)` (the field object now built
     inline in `save()`, priority left out when blank) and
     `changedFields(before, after)` (keys of `after` whose `JSON.stringify`
     differs from `before`).
   - Add state `opened: { draft, repositoryId }`; set it in `open()` for an
     existing card, after `repoId` is computed.
   - In `save()`, use `fieldsOf(draft)`. For an edit, send
     `changedFields(fieldsOf(opened.draft), fields)` plus `repository_id` only if
     the card has no `issue_ref` and `target.repositoryId !== opened.repositoryId`.
     Call `mutate` only when the patch has a key; `setEditing(null)` either way.
   - Tests: add a `choose(selector, value)` helper; add the three tests of
     Done when (the first one gives the card untrimmed acceptance criteria)
     before the "refreshes pending issue states" test; in "shows a
     tracked target as text and omits the target from PATCH", change the tier
     before submit, because an unchanged form now sends nothing.
   -> verify by `cd apps/frontend-web && npm ci && npx vitest run && npx tsc --noEmit && npx eslint . --max-warnings 239 && npm run build`
   Deps: none
   Traps: #725 merges first and also edits `BacklogView.tsx` and
   `projectMounted.test.tsx` in other places; rebase on it. The worktree has no
   `node_modules`.
   Skills: none
2. `docs/guides/planning-board.md`, after "there is no local-only board state to
   lose.": say that the edit form sends only the fields changed since it was
   opened, that the person's save wins on the same field, and that an unchanged
   form sends nothing. The repo has no changelog; the API is unchanged, so
   `openapi.yaml` stays.
   -> verify by `git diff --stat docs/guides/planning-board.md`
   Deps: 1
   Traps: none
   Skills: none

## Tests

`cd apps/frontend-web && npx vitest run`: all pass. The three new tests fail on
the old `BacklogView.tsx`.

Tried in a scratch copy before this plan: on the old code 3 failed and 54
passed in `projectMounted.test.tsx`; with the fix the full frontend suite
passed (387 on `38f6c3e`), `tsc` was clean and eslint stayed at 237 warnings.
Removing the `issue_ref` check, or ignoring the opened criteria, fails a test.

## Rollback

Revert the commit. No data or API change.

After the deploy, a tab opened earlier keeps the old bundle and can still put
back an older status until it is reloaded. Say so in the PR description.

## Deviations

## Evidence

- 1 red: `vitest run src/projectMounted.test.tsx` on dev → 3 failed, 54 passed
- 1: `vitest run` → 387 passed
- 1: `tsc`, `eslint` and `vite build` → no errors
- 2: docs/guides/planning-board.md
- O1: `vitest run src/projectMounted.test.tsx` → passed within the 387
- O2: `vitest run src/projectMounted.test.tsx` → passed within the 387

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 an empty PATCH is refused with 422, not run => fixed (plan/2026-12-25-730-card-form-changed-fields.md)
- agy-plan r1 F2 the verify command leaves out the build => fixed (plan/2026-12-25-730-card-form-changed-fields.md)
- agy-diff r1: 1 finding
- agy-diff r1 F1 the comment about an empty PATCH is wrong => fixed (apps/frontend-web/src/BacklogView.tsx)

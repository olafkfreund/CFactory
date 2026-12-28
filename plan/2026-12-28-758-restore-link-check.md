---
status: approved
issue: 758
tiers:
  1: "light - restores one line and adjusts its test, with an existing check"
reviewers:
  - agy (diff)   # the implementer's blind spots
files:
  - plan/2026-12-28-758-restore-link-check.md
  - apps/frontend-web/src/Markdown.tsx
  - apps/frontend-web/src/cards.test.tsx
dependencies: []
---

# Plan: restore the plain link check

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

PR 760 gave link addresses a fixed start so that CodeQL would see they are safe. The analysis of
`dev` after the merge shows that it does not: alert 173 is still open. The change has no use and its
comment is wrong.

## Proposed outcome

- **O1.** `safeHref` is the one-line check it was before PR 760.
- **O2.** The test for allowed addresses stays and passes.

## Design

Restore the function. Keep the new test, with the scheme in the case the author wrote.

For this sink the CodeQL rule does not look at how an address starts. It accepts only steps such as
replacing quotes or `encodeURI`. Rejected: adding one of them. It is not what makes the link safe, and
`encodeURI` breaks addresses that are already encoded. What remains is to dismiss alert 173 as a false
positive; the owner decides on that.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 the old check | `git diff f1b81c7b -- apps/frontend-web/src/Markdown.tsx` is empty | pre-merge |
| O2 allowed addresses | `src/cards.test.tsx`, "links only http and https addresses" | pre-merge |

## Steps

1. `apps/frontend-web/src/Markdown.tsx` and `cards.test.tsx` → verify by `npx vitest run`
   Deps: none
   Traps: none
   Skills: none

## Tests

The whole frontend suite and typecheck.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: `npx vitest run` → 408 passed
- 1: `npm run typecheck` → passed
- O1: `git diff f1b81c7b -- apps/frontend-web/src/Markdown.tsx` → empty
- O2: `npx vitest run src/cards.test.tsx` → 87 passed; 3 failed with the check removed

## Review triage

- agy-diff r1: 0 findings

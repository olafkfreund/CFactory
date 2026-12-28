---
status: approved
issue: 758
tiers:
  1: "standard - a few lines in one function, with a test; the function guards links from other people"
reviewers:
  - agy (plan)   # a second view on the allowlist
  - agy (diff)   # the implementer's blind spots
files:
  - plan/2026-12-28-758-markdown-link.md
  - apps/frontend-web/src/Markdown.tsx
  - apps/frontend-web/src/cards.test.tsx
dependencies: []
---

# Plan: CodeQL sees that a Markdown link is safe

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The CodeQL ratchet on `dev` has been red since 2026-11-16 because of alert 173 on the `href` in
`Markdown.tsx`. It is a false alert: `safeHref` lets only `http://` and `https://` through. While it is
open, the check cannot show a new alert.

## Proposed outcome

- **O1.** CodeQL no longer reports the `href` in `Markdown.tsx`.
- **O2.** Only `http` and `https` addresses become links, and their address stays whole.

## Design

`safeHref` returns the address with a fixed `https://` or `http://` in front of the rest, instead of the
string it was given. A fixed start is a form CodeQL recognises. The only visible difference: a scheme
written in capitals becomes small letters, which means the same.

Rejected: `new URL()` (it rewrites addresses, for example adds a slash, and throws on broken ones);
dismissing the alert (it comes back when the line moves, and the owner decides on dismissals).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 no alert on the link | alert 173 is closed by the first analysis of `dev`, and the ratchet is green | post-merge |
| O2 the same addresses | `src/cards.test.tsx`, "links only http and https addresses" | pre-merge |

## Steps

1. `apps/frontend-web/src/Markdown.tsx`: `safeHref`; test in `cards.test.tsx` → verify by
   `npx vitest run` in `apps/frontend-web`
   Deps: none
   Traps: the lint warning count may not grow.
   Skills: none

## Post-merge

1. Read alert 173 and the ratchet on `dev`. A pull request analysis proves nothing here: it reports
   only on changed lines. If the alert is still open, #758 stays open.

## Tests

The whole frontend suite, typecheck, lint and build.

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1 red: `npx vitest run src/cards.test.tsx` with the old `Markdown.tsx` → 1 failed, 86 passed
- 1: `npx vitest run` → 408 passed
- 1: `npm run typecheck`, `npm run lint`, `npm run build` → passed, 238 warnings of at most 239
- O2: `npx vitest run src/cards.test.tsx` → passed, part of the 408 above

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 A green pull request check does not prove that the old alert is gone => fixed (plan/2026-12-28-758-markdown-link.md)
- agy-plan r1 F2 No test with a capital HTTP address => fixed (apps/frontend-web/src/cards.test.tsx)
- agy-plan r1 F3 The build is not in the list of checks => fixed (plan/2026-12-28-758-markdown-link.md)
- agy-diff r1: 0 findings

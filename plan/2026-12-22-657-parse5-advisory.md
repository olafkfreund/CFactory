---
status: approved
issue: 657
tiers:
  1: "standard - lockfile change to a new major of a transitive package, covered by build, tests and the Trivy lockfile gate"
reviewers:
  - codex (diff) # The issue asks for a clean Codex diff review before merge.
files:
  - plan/2026-12-22-657-parse5-advisory.md
  - apps/frontend-web/package.json
  - apps/frontend-web/package-lock.json
dependencies:
  - apps/frontend-web/package.json # parse5 override
  - apps/frontend-web/package-lock.json # parse5 8.1.1, entities
---

# Plan: Clear the parse5 lockfile finding (CFactory#657)

## Why

`Build both Dockerfiles` fails: the Trivy lockfile scan reports CVE-2026-133245
(HIGH, parse5 7.3.0 in `apps/frontend-web/package-lock.json`, fixed in 8.1.1).

## Proposed outcome

- **O1.** The Trivy lockfile and image scans report no fixable HIGH or CRITICAL finding.
- **O2.** The frontend builds and its tests pass.

## Design

Force parse5 to exactly `8.1.1` with an `overrides` entry in the frontend
`package.json` (it is the lockfile root; the repository has no root
`package.json`). parse5 arrives only through `jsdom`, a test dependency, so this
crosses a major version there and the test suite covers it. `hast-util-raw` is
not in the lockfile, so no rendering test is needed.

`http-cache-semantics` (CVE-2026-93750) is added only if a scan reports it.
Neither runtime image installs npm (Python slim and nginx).

Rejected: a Trivy ignore entry, because a fixed version exists.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No fixable HIGH or CRITICAL finding | `Build both Dockerfiles` on the PR head | pre-merge |
| O2 The frontend builds and its tests pass | frontend CI jobs on the PR head | pre-merge |

## Steps

1. `apps/frontend-web/package.json`: add `"overrides": {"parse5": "8.1.1"}`, then
   regenerate `package-lock.json` with npm 11.19.1 → verify by `npm ci`, build,
   typecheck, tests and lint; only parse5 and entities change in the lockfile
   Deps: none
   Traps: npm 10 strips the `libc` fields from the lockfile.

## Post-merge

None.

## Tests

In `apps/frontend-web`: `npm ci`, `npm run build`, `npm run typecheck`,
`npm test`, `npm run lint`, `npm run format:check`.

## Rollback

Revert the PR. No data or configuration changes.

## Deviations

None yet.

## Evidence

- 1 red: `Build both Dockerfiles`, run 51070289370 → CVE-2026-133245
- 1: npm 11.19.1 lockfile diff changed only parse5 (8.1.1) and entities (9.0.0)
- 1: `npm ci`, build, typecheck, lint (0 errors, 238 warnings), format:check → exit 0; `npm test` → 329 passed on Node 22.23.0 and Node 26.15.1
- 1: local `trivy fs` on the lockfile → 0 findings

## Review triage

None yet.

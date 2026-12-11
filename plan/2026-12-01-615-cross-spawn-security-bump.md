---
status: approved
issue: 615
spec: spec/2026-12-01-615-cross-spawn-security-bump.md
coders:
  1: codex # Update the single npm lockfile resolution and inspect the result.
reviewers:
  - claude # Review the resolver scope, CI evidence and relay sequencing.
  - claude # Review the implementation diff against the approved constraints.
files:
  - intent/2026-12-01-615-cross-spawn-security-bump.md
  - spec/2026-12-01-615-cross-spawn-security-bump.md
  - plan/2026-12-01-615-cross-spawn-security-bump.md
  - apps/frontend-web/package-lock.json
dependencies:
  - apps/frontend-web/package-lock.json
---

# Plan — Clear CFactory's cross-spawn advisory

Update the frontend's transitive `cross-spawn` resolution from 7.0.6 to the patched 7.1.0. The existing ESLint range `^7.0.6` permits 7.1.0. Keep the manifest unchanged. The published package metadata for both versions has the same Node engine and dependency ranges.

## Steps

1. The manager fetches current `origin/dev` and integrates it into the task branch if needed. In `apps/frontend-web`, use the Node version from `.nvmrc`, record `node --version` and `npm --version`, and run `npm update cross-spawn --package-lock-only --ignore-scripts --no-audit --no-fund`. Inspect the lockfile diff. Verify that `packages["node_modules/cross-spawn"].version` is `7.1.0` and that the diff contains only its resolution record. If the resolver produces unrelated changes or cannot select the target, report its output before changing the manifest or broadening the scope. The manager verifies and commits the tested change.
2. Run the checks below. Publish a PR to `dev` with `Closes #615` and links to the three artifacts. Require normal CI, including the `Build both Dockerfiles` and `Frontend typecheck + build` jobs, on the exact PR head. Confirm the step named `Trivy scan frontend lockfile (bundled JS deps, incl. dev)` passed. The earlier failure showed CVE-2026-137199 in that step. The manager verifies the scan directly and records the run link. Branch protection does not require the Docker job. Merge after the required checks and the scan pass.
3. Bring the updated `dev` into [CFactory relay #614](https://github.com/olafkfreund/CFactory/pull/614), resolve any overlap within its approved scope, and verify fresh backend and Docker results directly before any relay merge. Continue publication from the relay task when its checks are green.

## Tests

- Run `git diff --check`. Compare the lockfile diff to the base and verify the frontend manifest is unchanged. Confirm the patched version with `npm ls cross-spawn` after a clean install.
- From `apps/frontend-web`, run `npm ci --include=dev`, `npm run lint`, `npm run format:check`, `npm test`, `npm run typecheck` and `npm run build`. The lint command exercises the dependency's consumer.
- Check the Docker scan step and frontend jobs on the actual PR head before merging. Check the same Docker scan step and `Backend pytest` on the refreshed relay head.

## Rollback

Close or revise the unmerged PR if the resolver, frontend checks or Docker scan fails. If the merged update causes a regression, revert the PR through normal CI, keeping relay publication on hold until a patched resolution passes the scan.

## Draft review

Claude Opus rated the plan ready and confirmed the version range, registry metadata and CI scan. The manager verified that branch protection does not require the Docker job and will check that scan directly before either merge. The plan now records Node and npm versions and mirrors the frontend CI checks. The lockfile-only resolver result remains unverified until implementation.

## Deviations

The planned npm update selected 7.1.2. To keep the approved 7.1.0 target, A scratch manifest pinned `cross-spawn` 7.1.0 as a dev dependency and npm generated its record with `npm install --package-lock-only --ignore-scripts --no-audit --no-fund`. The resulting lockfile change replaces only the version, tarball URL and integrity for the existing transitive entry. The manifest is unchanged.

Node 26.14.0 and npm 11.19.1 passed the clean install, `npm ls cross-spawn` (7.1.0 via ESLint), lint, format check, 309 unit tests, typecheck and production build.

---
status: approved
issue: 615
intent: intent/2026-12-01-615-cross-spawn-security-bump.md
---

# Spec — Clear CFactory's cross-spawn advisory

## Design

Update the transitive `cross-spawn` resolution from 7.0.6 to the patched 7.1.0 in `apps/frontend-web/package-lock.json`. ESLint already allows 7.1.0 through its `^7.0.6` range. Use npm to update the lockfile and review the diff for unrelated changes. Keep `apps/frontend-web/package.json` unchanged. If npm cannot resolve the patch using the current range, return with the resolver evidence before changing the manifest.

After the dependency PR passes CI and lands on `dev`, refresh [relay PR #614](https://github.com/olafkfreund/CFactory/pull/614) against that revision and re-run its gates.

## Alternatives rejected

- Add a top-level dependency or override. The existing transitive range admits the patched version.
- Include the bump in #614. The Docker scan fails on the dependency already in `dev`, and an independent PR can verify and land the fix separately.
- Change scanner settings. The existing gate can verify that the patched resolution clears the advisory.

## Risks

The patch affects the ESLint process-spawning dependency. A clean install and normal frontend CI check that npm still resolves the toolchain and that it runs. Review the lockfile diff for incidental dependency updates.

## Verification

Use npm's lockfile to confirm the resolved version and perform a clean install. Run the existing frontend typecheck and build. Require the regular Docker job and its frontend-lockfile scan to pass on the dependency PR and confirm CVE-2026-137199 clears. Recheck both backend and Docker gates on #614 after the dependency merge.

---
status: approved
issue: 615
author: olafkfreund
---

# Intent — Clear the CFactory frontend cross-spawn advisory

## Problem

The CFactory Docker gate reports CVE-2026-137199 against `cross-spawn` 7.0.6, which is already in the frontend lockfile on `dev`. The check blocks the runtime receipt relay in #614. [Failing Docker job](https://github.com/olafkfreund/CFactory/actions/runs/46669453408/job/142720343567).

## Proposed outcome

CFactory resolves a patched version of `cross-spawn` and passes the existing frontend and Docker gates. The relay can then be rechecked on updated `dev`.

## Affected users and systems

The CFactory frontend dependency tree and its pre-merge CI jobs.

## Constraints

Limit the dependency change to the advisory fix. Preserve normal branch protection and scanning. Merge to `dev` only after CI passes.

## Open questions

Can the patched version reported by Trivy be resolved using the existing dependency range?

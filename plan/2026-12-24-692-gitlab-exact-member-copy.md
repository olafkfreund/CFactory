---
status: approved
issue: 692
tiers:
  1: "standard: a byte copy of hub code that was designed, reviewed and tested as heavy work in Factory#4056; over 40 lines, the drift gate checks it"
reviewers:
  - agy (plan)   # is a copy enough, or does this repo use the old behaviour somewhere
  - agy (diff)   # the callers in this repo
files:
  - plan/2026-12-24-692-gitlab-exact-member-copy.md
  - apps/backend/runners/github/providers/gitlab_provider.py
  - .github/workflows/factory-github-drift.yml
dependencies: []
---

# Plan: take over the exact GitLab member check from the hub

## Why

`check_permissions` in this repo's copy of the GitLab provider asks GitLab for
members that match a search text and trusts the first hit. That hit can be
another person with a similar name. The hub fixed this in Factory#4056: it looks
up the exact user name, then that user's membership by id, and answers `none`
for anything unclear, inactive or expired.

## Proposed outcome

- **O1.** The copy is byte-identical to the hub's file at the pinned commit.
- **O2.** The existing provider tests of this repo pass with it.

## Design

Copy the hub file at `2b8c9b8446f5bedc74081f08b4c3bd145d8891ac` and move
`HUB_SHA` to that commit. No line is written here by hand: the drift gate
refuses a changed copy. The behaviour is tested in the hub
(`tests/test_gitlab_check_permissions.py`), so no test is
copied.

Rejected: a local fix. The drift gate would fail, and four repos would differ.

Between the old and the new pin only this file changed in
`shared/factory-github`. The new pin is on hub `main`, as the gate demands.

Risk: a GitLab token that may not read `/api/v4/users` now gets `none` where it
got a role before. That is the safe side; the log says "GitLab user lookup".

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 The copy is byte-identical to the hub's file | `python3 check_factory_github_drift.py --canonical <hub tree> --service apps/backend/runners/github`, the drift gate | pre-merge |
| O2 The provider tests pass | `pytest tests/test_git_providers.py tests/test_git_base_url_ssrf.py tests/test_git_config.py tests/test_issue_import.py tests/test_capabilities.py tests/test_status_writeback.py` (a regression check) | pre-merge |

## Steps

1. `apps/backend/runners/github/providers/gitlab_provider.py`: replace with the
   hub's file. `.github/workflows/factory-github-drift.yml`: `HUB_SHA` to
   `2b8c9b8446f5bedc74081f08b4c3bd145d8891ac`. Check: the drift checker.
   Deps: none
   Traps: never edit the copy; fix the hub first.
   Skills: none

## Post-merge

1. Nothing beyond the next normal release.

## Tests

The hub's drift checker, and `pytest tests/test_git_providers.py tests/test_git_base_url_ssrf.py tests/test_git_config.py tests/test_issue_import.py tests/test_capabilities.py tests/test_status_writeback.py`. 

## Rollback

Revert the commit.

## Deviations

None yet.

## Evidence

- 1: 0f3a9e21a5
- 1: `python3 check_factory_github_drift.py --canonical <hub tree> --service apps/backend/runners/github` → OK: apps/backend/runners/github matches the canonical layer at hub commit 2b8c9b8446f5bedc74081f08b4c3bd145d8891ac
- O1: `python3 check_factory_github_drift.py --canonical <hub tree> --service apps/backend/runners/github` → OK: apps/backend/runners/github matches the canonical layer at hub commit 2b8c9b8446f5bedc74081f08b4c3bd145d8891ac
- O2: `pytest tests/test_git_providers.py tests/test_git_base_url_ssrf.py tests/test_git_config.py tests/test_issue_import.py tests/test_capabilities.py tests/test_status_writeback.py` → 196 passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 medium plan/2026-12-24-692-gitlab-exact-member-copy.md:48-49,53-56,66: Verification steps are underspecified and O2 does not fail without the change. `## Done when` and ` => fixed (89edc38f4a)
- agy-plan r1 F2 low plan/2026-12-24-692-gitlab-exact-member-copy.md:9-12: `files:` lists only `apps/backend/runners/github/providers/gitlab_provider.py` under the vendored tree, whereas  => fixed (89edc38f4a)
- agy-plan r1 F3 low plan/2026-12-24-692-gitlab-exact-member-copy.md:4-5: Tier `standard` is borderline against the rubric's "security ... regardless of size" rule for `heavy`, because `c => fixed (89edc38f4a)
- agy-diff r1: 1 finding
- agy-diff r1 F1 low tests/test_git_providers.py, tests/test_git_base_url_ssrf.py, tests/test_git_config.py, tests/test_issue_import.py, tests/test_capabilities.py, tests/test_status_writ => rejected: O2 is a regression check by design; the behaviour is tested in the hub

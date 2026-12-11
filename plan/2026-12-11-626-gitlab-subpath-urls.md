---
status: draft
issue: 626
spec: spec/2026-12-11-626-gitlab-subpath-urls.md
coders:
  1: agy # owner rule (2026-12-10): Codex and agy implement, Claude manages; Codex has no shell this session
tiers:
  1: "standard — URL logic in three files with regression tests"
reviewers:
  - agy (plan) # agent-team: the step is not light; Codex, the default plan reviewer, cannot run shell commands this session
  - claude (diff) # a provider other than the implementer (agy)
files:
  - apps/backend/cfactory/git_config.py
  - apps/backend/runners/github/providers/gitlab_provider.py
  - apps/backend/cfactory/reconcile.py
  - tests/test_tfactory_ingest_git_url.py
  - tests/test_git_providers.py
  - tests/test_reconcile.py
  - plan/2026-12-11-626-gitlab-subpath-urls.md
dependencies: []
---

# Plan: GitLab under a sub-path gets the right clone, web and API URLs

CFactory, branch `fix/626-gitlab-subpath-urls` off `dev`. The PR says `Closes #626`.

## Decisions carried from the spec

- `clone_url` (`apps/backend/cfactory/git_config.py`, about lines 380-402): for the non-GitHub branch, compute `mount = urlsplit(base).path.rstrip("/").removesuffix("/api/v4").strip("/")` only when `kind == GITLAB` (other providers keep host only) and return `f"https://{host}/{mount + '/' if mount else ''}{project.strip('/')}.git"`. GitHub and GHE branches unchanged.
- `GitLabProvider.__post_init__` (`apps/backend/runners/github/providers/gitlab_provider.py`, about line 58): first line `self._base_url = self._base_url.rstrip("/").removesuffix("/api/v4")`. Nothing else in the provider changes.
- `match_repository` (`apps/backend/cfactory/reconcile.py`, about lines 37-55): replace the shortcut and the `roots` line with: `matching = [(cid, mount) for cid, mount in candidates if not mount or repo.namespace.startswith(f"{mount}/")]`; if none → `"connect_required"`; `longest = max(len(m) for _, m in matching)`; `best = [cid for cid, m in matching if len(m) == longest]`; more than one → `"ambiguous"`; `path = repo.namespace[len(mount) + 1:] if mount else repo.namespace` for the chosen mount. The existing address checks and the `casefold()` return stay on `path`.
- `unsupported_mount_prefix` stays in `openapi.yaml` and the frontend type; no change there.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Mounted GitLab clone URL keeps the path | new test in tests/test_tfactory_ingest_git_url.py | pre-merge |
| O2 GitLab API calls and note links use the mount once | new test in tests/test_git_providers.py | pre-merge |
| O3 Reconciler matches mounted connections with the inner path | updated and new tests in tests/test_reconcile.py | pre-merge |
| O4 GitHub, GHE and unmounted GitLab unchanged | the existing tests in the three files pass | pre-merge |

## Steps

1. Apply the decisions in the three source files. Tests:
   - `tests/test_tfactory_ingest_git_url.py`: `clone_url("gitlab", "https://gitlab.example.com:8443/mount/api/v4", "acme/widgets") == "https://gitlab.example.com:8443/mount/acme/widgets.git"`, the same with base `.../mount`, and with a nested mount `/a/b/api/v4`. Check the real `clone_url` signature and argument order first and match it.
   - `tests/test_git_providers.py`: `GitLabProvider(_repo="g/r", _base_url="https://h/mount/api/v4")._base_url == "https://h/mount"`, same for `"https://h/mount/"` and `"https://gitlab.com"` (unchanged).
   - `tests/test_reconcile.py`: change `test_ambiguous_authority_and_unsupported_mount_are_reported` (about line 241; the assertion near line 276) so the mounted repository maps to the mounted connection with the inner path; add a case with mounts `a` and `a/b` where `a/b/x/r` picks `a/b` with path `x/r`, and two connections with the same mount give `ambiguous`. Rename the test if its name no longer fits.
   → verify by:
   ```bash
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py tests/test_git_config.py tests/test_git_mixed_resolution.py tests/test_git_install.py -q
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff check apps/backend/cfactory/git_config.py apps/backend/cfactory/reconcile.py apps/backend/runners/github/providers/gitlab_provider.py tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff format --check apps/backend/cfactory/git_config.py apps/backend/cfactory/reconcile.py apps/backend/runners/github/providers/gitlab_provider.py tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; without it the shared venv may import another checkout's `cfactory`.
   - Use `/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin`; the worktree has no venv.
   - Do not touch the GitHub `api.github.com` mapping or the GHE `/api/v3` handling.
   - `apps/frontend-web/src/projectMounted.test.tsx` mocks the reason string; leave it.

## Post-merge

None.

## Tests

The commands under step 1, all green.

## Rollback

Revert the merge commit.

## Deviations

None yet.

## Evidence

## Review triage

---
status: approved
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
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/git_install.py
  - tests/test_git_install.py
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

- `apps/backend/cfactory/git_config.py`: add `def gitlab_web_root(base_url: str | None) -> str: return (base_url or "https://gitlab.com").strip().rstrip("/").removesuffix("/api/v4")` with a one-line docstring. In `clone_url` (about lines 380-402), for `kind == GITLAB`: `mount = urlsplit(gitlab_web_root(base_url)).path.strip("/")` and return `f"https://{host}/{mount + '/' if mount else ''}{project.strip('/')}.git"`. GitHub, GHE and other providers unchanged.
- `apps/backend/cfactory/git_providers.py` `build_provider` (about lines 1076-1080): `kwargs["_base_url"] = gitlab_web_root(base_url)` inside the existing `if base_url:`. Do NOT edit anything under `apps/backend/runners/github/` (vendored; the `factory-github canonical drift` check fails on any edit).
- `apps/backend/cfactory/git_install.py`: `authorize_url` (about line 405) returns `f"{gitlab_web_root(base_url)}/oauth/authorize?{query}"`; `_gitlab_token_call` (about line 606) uses `base_url=gitlab_web_root(base_url)`.
- `apps/backend/cfactory/reconcile.py`: add `_match(repo, hosts) -> tuple[int, str] | str` holding today's body of `match_repository` with these changes for `repo.provider == GITLAB`: `matching = [(cid, m) for cid, m in candidates if not m or repo.namespace[: len(m) + 1].casefold() == f"{m}/".casefold()]`; none → `"connect_required"`; `longest = max(len(m) for _, m in matching)`; `best = [(cid, m) for cid, m in matching if len(m) == longest]`; `len(best) > 1` → `"ambiguous"`; `cid, mount = best[0]`; `path = repo.namespace[len(mount) + 1 :] if mount else repo.namespace`. Other providers keep today's code (shortcut comment changed to name only non-GitLab providers). The address checks run on `path`; `_match` returns `(cid, path)` (case kept). `match_repository(repo, hosts)` becomes: `m = _match(repo, hosts); return m if isinstance(m, str) else (m[0], m[1].casefold())`. In `_link_project` (about lines 90-110) call `_match`, use `(cid, path.casefold())` as the index key and `project=path` for a new row.
- `unsupported_mount_prefix` stays in `openapi.yaml` and the frontend type (still used for non-GitLab mounts).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Mounted GitLab clone URL keeps the path | new test in tests/test_tfactory_ingest_git_url.py | pre-merge |
| O2 GitLab API calls and note links use the mount once | new test in tests/test_git_providers.py | pre-merge |
| O3 Reconciler matches mounted connections with the inner path | updated and new tests in tests/test_reconcile.py | pre-merge |
| O4 GitHub, GHE and unmounted GitLab unchanged | the existing tests in the three files pass | pre-merge |

## Steps

1. Apply the decisions in the four source files. Tests:
   - `tests/test_tfactory_ingest_git_url.py`: mounted GitLab clone URL with base `.../mount/api/v4`, `.../mount` and a nested `/a/b/api/v4`; check the real `clone_url` signature first.
   - `tests/test_git_providers.py`: `build_provider` for GitLab with `https://h/mount/api/v4` and `https://h/mount/` gives `_base_url == "https://h/mount"`; with no base it stays `https://gitlab.com`; one provider call through an `httpx.MockTransport` (see how the file builds GitLab providers with a transport) requests path `/mount/api/v4/projects/...`, not `/api/v4/api/v4` and not without `/mount`; a parsed note's URL is `https://h/mount/g/r/-/issues/<n>#note_<id>`.
   - `tests/test_git_install.py`: the GitLab authorize URL and the token call for base `https://h/mount/api/v4` use `https://h/mount/oauth/...`.
   - `tests/test_reconcile.py`: change `test_ambiguous_authority_and_unsupported_mount_are_reported` (about line 241, assertion near 276) so the mounted GitLab repository links to the mounted connection, the new row's `project` is the inner path, and a second reconcile run adds no row; add cases: mounts `a` and `a/b` → `a/b/x/r` picks `a/b` with path `x/r`; two connections with the same mount → `ambiguous`; mount `Mount` matches namespace `mount/acme/w`. Keep a case where a non-GitLab mounted connection still gives `unsupported_mount_prefix`. Rename the test if its name no longer fits.
   → verify by:
   ```bash
   PYTHONPATH=apps/backend /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/pytest tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py tests/test_git_config.py tests/test_git_mixed_resolution.py tests/test_git_install.py tests/test_projects.py -q
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff check apps/backend/cfactory/git_config.py apps/backend/cfactory/reconcile.py apps/backend/cfactory/git_providers.py apps/backend/cfactory/git_install.py tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py tests/test_git_install.py
   /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin/ruff format --check apps/backend/cfactory/git_config.py apps/backend/cfactory/reconcile.py apps/backend/cfactory/git_providers.py apps/backend/cfactory/git_install.py tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py tests/test_git_install.py
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; without it the shared venv may import another checkout's `cfactory`.
   - Use `/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin`; the worktree has no venv.
   - Never edit `apps/backend/runners/github/` (vendored, drift-checked).
   - Do not touch the GitHub `api.github.com` mapping or the GHE `/api/v3` handling.
   - `apps/frontend-web/src/projectMounted.test.tsx` mocks the reason string; leave it.

## Post-merge

None.

## Tests

The commands under step 1, all green.

## Rollback

Revert the merge commit.

## Deviations

- Step 1: `reconcile.py` splits the connection choice out of `_match` into `_select_gitlab_connection` and `_select_connection` to stay within ruff's PLR0911 return limit; same behaviour as the decisions.

## Evidence

- 1: `PYTHONPATH=apps/backend pytest tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py tests/test_git_config.py tests/test_git_mixed_resolution.py tests/test_git_install.py tests/test_projects.py -q` → 184 passed
- 1: `ruff check` on the four source files and the new tests → clean (pre-existing findings in tests/test_git_install.py and tests/test_git_providers.py unchanged from dev); `ruff format --check` → only tests/test_git_install.py, already unformatted on dev
- 1 red: `PYTHONPATH=apps/backend pytest tests/test_tfactory_ingest_git_url.py tests/test_git_providers.py tests/test_reconcile.py tests/test_git_install.py -q` (before the change) → 5 failed, e.g. assert 'https://gitlab.acme.dev/g/p.git' == 'https://gitlab.acme.dev/mount/g/p.git'
- O1: `pytest tests/test_tfactory_ingest_git_url.py -q -k mount` → passed
- O2: `pytest tests/test_git_providers.py tests/test_git_install.py -q -k mounted` → passed
- O3: `pytest tests/test_reconcile.py -q` → passed
- O4: `pytest tests/test_git_config.py tests/test_git_mixed_resolution.py tests/test_git_install.py -q` → passed

## Review triage

- claude-diff r1: 1 finding
- claude-diff r1 F1 the unknown-provider assert ended up inside the new GitLab test => fixed (moved back)
- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] gitlab_provider.py is vendored and drift-checked => fixed (plan: normalise in build_provider)
- agy-plan r1 F2 [blocker] _link_project stores the mounted namespace => fixed (plan: _match returns the inner path, stored as project)
- agy-plan r1 F3 [blocker] GitLab OAuth URLs keep /api/v4 => fixed (plan: gitlab_web_root in git_install)
- agy-plan r1 F4 provider test misses the request path and note URL => fixed (plan: MockTransport and note tests)
- agy-plan r1 F5 case-sensitive mount, non-GitLab mounts, unbound mount => fixed (plan: casefold compare, GitLab only, keep (cid, m))

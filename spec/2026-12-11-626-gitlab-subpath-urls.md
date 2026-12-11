---
status: approved
issue: 626
intent: intent/2026-12-11-626-gitlab-subpath-urls.md
---

# Spec: GitLab under a sub-path gets the right clone, web and API URLs

## Design

- New helper `gitlab_web_root(base_url: str | None) -> str` in `apps/backend/cfactory/git_config.py`: `(base_url or "https://gitlab.com").strip().rstrip("/").removesuffix("/api/v4")`. It is the one place that turns a stored GitLab `base_url` (with or without `/api/v4`, with or without a mount) into the web root with the mount kept.
- `clone_url` (`git_config.py`, about lines 380-402): for `kind == GITLAB`, `https://{netloc}{/mount}/{project}.git`, where the mount is the path of `gitlab_web_root(base_url)`. Other providers unchanged.
- `build_provider` (`apps/backend/cfactory/git_providers.py`, about lines 1076-1080): pass `_base_url=gitlab_web_root(base_url)` when `base_url` is set. `apps/backend/runners/github/` is vendored from Factory and drift-checked, so the provider is not edited; every request path there starts with `/api/v4`, note links append `/{repo}/-/...` and the Duo URL appends `/api/v4/...`, so a normalised web root makes all three correct.
- GitLab OAuth (`apps/backend/cfactory/git_install.py`, `authorize_url` about line 405 and `_gitlab_token_call` about line 606): build from `gitlab_web_root(base_url)` instead of `(base_url or 'https://gitlab.com').rstrip('/')`.
- Reconciler (`apps/backend/cfactory/reconcile.py`): a private `_match(repo, hosts)` returns `(connection_id, inner_path)` with the case kept, or a reason string. For GitLab, candidates are connections whose mount is empty or a case-insensitive prefix of the namespace followed by `/`; the longest mount wins; two with the same longest mount is `ambiguous`; none is `connect_required`; the inner path is the namespace without the mount and its slash. Other providers keep today's rule, including `unsupported_mount_prefix` for a mounted connection. The address checks run on the inner path. `match_repository` keeps its contract by returning `(connection_id, inner_path.casefold())` from `_match`, so `projects.py` is unchanged. `_link_project` uses `_match` and stores `project=inner_path` (case kept) on a new `GitRepositoryRow`, and the casefolded key for the index.

## Alternatives rejected

- Normalising inside `GitLabProvider`: `runners/github/` is vendored from Factory and the drift check would fail.
- Storing a separate web root on the connection: a schema change for a value derivable from `base_url`.

## Risks

- A tenant whose stored GitLab `base_url` already has a path that is not a mount (unlikely; GitLab has no other API root) would now see that path in clone URLs.
- Reconciler: a repository that matched an unmounted connection before still matches it when no mounted connection covers it.

## Verification

- O1: unit test in `tests/test_tfactory_ingest_git_url.py` for the mounted clone URL, with and without `/api/v4`.
- O2: tests in `tests/test_git_providers.py`: `build_provider` for GitLab with `https://h/mount/api/v4` and `https://h/mount` gives `_base_url == "https://h/mount"`; a request through an `httpx.MockTransport` hits `/mount/api/v4/projects/...` once; a parsed note URL has `/mount` once and no `/api/v4`. A test in `tests/test_git_install.py` for the mounted OAuth authorize and token URLs.
- O3: `tests/test_reconcile.py`: the mounted repository links to the mounted connection and the stored row's `project` is the inner path; a second reconcile adds no duplicate; two mounts of different length pick the longest; a mixed-case mount matches.
- O4: the existing GitHub, GHE and GitLab tests in those files pass unchanged.

---
status: approved
issue: 626
intent: intent/2026-12-11-626-gitlab-subpath-urls.md
---

# Spec: GitLab under a sub-path gets the right clone, web and API URLs

## Design

- `clone_url` (`git_config.py`, about lines 380-402): for a non-GitHub provider, keep the path of `base_url` with a trailing `/api/v4` (GitLab) removed, using the same rule as `registry_connection_identity` (lines 405-419). Result `https://{netloc}{/mount}/{project}.git`; an empty mount gives today's URL.
- `GitLabProvider.__post_init__`: normalise `self._base_url = self._base_url.rstrip("/").removesuffix("/api/v4")`. Every request path already starts with `/api/v4`, note links append `/{repo}/-/...`, and the Duo URL appends `/api/v4/...`, so all three become correct with the mount kept.
- `reconcile.match_repository` (lines 37-55): candidates are the connections whose mount is empty or a path prefix of `repo.namespace` (`namespace.startswith(mount + "/")`). Keep the ones with the longest mount; more than one is `ambiguous`, none is `connect_required`. The repository path is the namespace with that mount and its slash removed; the address checks then run on that path as today. Delete the shortcut comment and the `unsupported_mount_prefix` return.

## Alternatives rejected

- A new `gitlab_urls()` helper shared by all call sites: the provider package (`runners`) does not import `cfactory`; one `removesuffix` there is smaller than a new dependency between packages.
- Storing a separate web root on the connection: a schema change for a value derivable from `base_url`.

## Risks

- A tenant whose stored GitLab `base_url` already has a path that is not a mount (unlikely; GitLab has no other API root) would now see that path in clone URLs.
- Reconciler: a repository that matched an unmounted connection before still matches it when no mounted connection covers it.

## Verification

- O1: unit test in `tests/test_tfactory_ingest_git_url.py` for the mounted clone URL, with and without `/api/v4`.
- O2: unit test in `tests/test_git_providers.py`: a provider built with `https://h/mount/api/v4` and with `https://h/mount` both have `_base_url == "https://h/mount"`; an issue-comment URL has no `/api/v4`.
- O3: `tests/test_reconcile.py::test_ambiguous_authority_and_unsupported_mount_are_reported` is changed to expect the mounted connection and the inner path; one new case for two mounts of different length.
- O4: the existing GitHub, GHE and GitLab tests in those files pass unchanged.

---
status: approved
issue: 626
author: olafkfreund
---

# Intent: GitLab under a sub-path gets the right clone, web and API URLs

## Problem

A self-hosted GitLab can live under a path, e.g. a connection `base_url` of `https://gitlab.example.com:8443/mount/api/v4`. Today:

- `clone_url` (`apps/backend/cfactory/git_config.py`) keeps only the host, so `acme/widgets` clones from `https://gitlab.example.com:8443/acme/widgets.git`, a different repository on the same server;
- `GitLabProvider` (`apps/backend/runners/github/providers/gitlab_provider.py`) uses `base_url` as the client root and then requests `/api/v4/...`, so a base that already ends in `/api/v4` calls `/mount/api/v4/api/v4/...`, and note links contain `/api/v4`;
- the registry reconciler (`apps/backend/cfactory/reconcile.py`) therefore skips mounted connections with `unsupported_mount_prefix`.

## Proposed outcome

- **O1.** For a GitLab connection under a path, the clone URL keeps the path: `https://gitlab.example.com:8443/mount/acme/widgets.git`.
- **O2.** GitLab API calls and note links use the web root with the path once, whether the stored `base_url` ends in `/api/v4` or not.
- **O3.** The reconciler matches a repository under a mounted connection to that connection, with the path inside the mount, instead of reporting `unsupported_mount_prefix`.
- **O4.** GitHub, GitHub Enterprise and unmounted GitLab URLs are unchanged.

## Affected users and systems

CFactory backend: git configuration, the GitLab provider, the project registry reconciler. Tenants on self-hosted GitLab under a path.

## Constraints

`validate_base_url` stays the trust boundary. No schema or API change; `unsupported_mount_prefix` may stay in the OpenAPI enum and frontend as an unused value.

## Open questions

None.

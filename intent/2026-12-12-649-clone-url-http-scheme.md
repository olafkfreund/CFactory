---
status: approved
issue: 649
author: olafkfreund
---

# Intent: a connection stored with http:// gets an http:// clone URL

## Problem

`clone_url` (`apps/backend/cfactory/git_config.py`) builds the clone URL the test stage sends to TFactory as `git_url`. It always writes `https://`, also when the connection's `base_url` is `http://`, which `validate_base_url` accepts. TFactory uses `git_url` to clone and register a project it does not know yet, and it allows `http://` clone URLs. For a host that serves plain http only, the `https://` URL cannot be cloned, so the test stage cannot register the project.

The behaviour is older than #634, which repeated it on the GitLab sub-path branch. Confirmed with a failing test against `dev`; a real clone against an http host was not run.

## Proposed outcome

- **O1.** For a connection whose `base_url` is `http://` and whose host is the clone host, `clone_url` returns an `http://` URL (GitLab, GitLab on a sub-path, GitHub Enterprise).
- **O2.** Every `https://` connection, and github.com (also when no base URL is stored), gets the same URL as today.

## Affected users and systems

Tenants whose git host is reachable over plain http only, through the card test stage and TFactory's project self-registration.

## Constraints

- The clone URL for github.com stays `https://github.com/...`, whatever scheme the API root was stored with.
- No change to how CFactory itself calls the host's API.

## Open questions

None.

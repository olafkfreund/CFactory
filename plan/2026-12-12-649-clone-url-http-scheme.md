---
status: approved
issue: 649
spec: spec/2026-12-12-649-clone-url-http-scheme.md
tiers:
  1: "light — a few changed lines in one function plus tests, with an existing check"
reviewers:
  - "claude (diff): default diff review; no plan review, the only step is light and has a check"
files:
  - apps/backend/cfactory/git_config.py
  - tests/test_tfactory_ingest_git_url.py
  - plan/2026-12-12-649-clone-url-http-scheme.md
dependencies: []
---

# Plan: a connection stored with http:// gets an http:// clone URL

CFactory, branch `fix/649-clone-url-http-scheme` off `dev`. The PR says `Closes #649`.

## Decisions carried from the spec

- In `clone_url` (`apps/backend/cfactory/git_config.py`), split the base URL once (`parsed = urlsplit((base_url or "").strip())`, `netloc = parsed.netloc`), and after `host` is chosen compute `scheme = "http" if parsed.scheme == "http" and host == netloc else "https"`. Both return statements use `f"{scheme}://..."`.
- github.com stays `https`: there `host` differs from `netloc` (no base URL, or `api.github.com`).
- Nothing else changes: port, GitLab sub-path, project, the `None` cases, and CFactory's own API calls.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 An http:// connection on its own host gets an http:// clone URL | new test test_clone_url_keeps_the_scheme_of_an_http_connection in tests/test_tfactory_ingest_git_url.py, red before the change | pre-merge |
| O2 https connections and github.com get the same URL as today | new test test_clone_url_for_github_com_is_always_https and the existing tests in tests/test_tfactory_ingest_git_url.py | pre-merge |

## Steps

1. `tests/test_tfactory_ingest_git_url.py`, after `test_clone_url_keeps_gitlab_mount_path`: add
   - `test_clone_url_keeps_the_scheme_of_an_http_connection`, parametrized over `("gitlab", "http://gitlab.internal:8080", "http://gitlab.internal:8080/g/p.git")`, `("gitlab", "http://gitlab.internal/gitlab/api/v4", "http://gitlab.internal/gitlab/g/p.git")`, `("github", "http://ghe.internal/api/v3", "http://ghe.internal/g/p.git")`;
   - `test_clone_url_for_github_com_is_always_https`: `clone_url("github", "http://api.github.com", "g/p") == "https://github.com/g/p.git"`.

   Run them and record the failure of the first, then make the change in `clone_url`.

   → verify by:
   ```bash
   V=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -m pytest -q -p no:cacheprovider tests/test_tfactory_ingest_git_url.py tests/test_git_mixed_resolution.py tests/test_card_stage_actions.py
   PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
   ```
   Deps: none
   Traps:
   - Run pytest from the worktree root with `PYTHONPATH=apps/backend`; the worktree has no venv, so use the main clone's.
   - The second new test passes before the change; only the first is the red test.
   - New test functions need `-> None` and typed arguments.
   - Commit with `--no-verify`: the shared venv fails unrelated pre-commit hooks; CI runs the same gates.

## Post-merge

None.

## Tests

The step's two commands. Expected: every test in the three files passes and the ratchet says PASSED.

## Rollback

Revert the commit.

## Deviations

- The PR body carries no `check_plan_evidence.py --pr-body` block: CFactory has no such script.
- The changed code carries a one-line comment naming #649.
- After the diff review (ca6b6bb): "github.com stays https" is decided on the lower-cased hostname (`github.com`, `api.github.com`, any port, any provider), not on the raw netloc as the spec's Design says; `http://github.com`, `http://GitHub.com`, `http://API.GITHUB.COM` and `http://api.github.com:80` gave `http://` clone URLs before. For a GitHub connection the clone host for those is `github.com`.
- After the diff review (ca6b6bb): userinfo in the base URL is dropped from the clone URL.

## Evidence

- 1 red: `PYTHONPATH=apps/backend pytest -q tests/test_tfactory_ingest_git_url.py -k "http_connection or always_https"` before the change → 3 failed, 1 passed (the three http cases fail; the github.com case passes)
- 1: 62f0a11
- 1: `PYTHONPATH=apps/backend pytest -q tests/test_tfactory_ingest_git_url.py tests/test_git_mixed_resolution.py tests/test_card_stage_actions.py` → 97 passed
- 1: `python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts` → ratchet PASSED: no changed file regressed; new violations: none.
- 1: `ruff format --check apps/backend/cfactory/git_config.py tests/test_tfactory_ingest_git_url.py` → 2 files already formatted
- 1: ca6b6bb
- 1: after the diff review fixes and the merge of origin/dev, the same three files → 103 passed; ratchet PASSED
- O1: `PYTHONPATH=apps/backend pytest -q tests/test_tfactory_ingest_git_url.py tests/test_git_mixed_resolution.py tests/test_card_stage_actions.py` → 97 passed, including test_clone_url_keeps_the_scheme_of_an_http_connection
- O2: `PYTHONPATH=apps/backend pytest -q tests/test_tfactory_ingest_git_url.py tests/test_git_mixed_resolution.py tests/test_card_stage_actions.py` → 97 passed, including test_clone_url_for_github_com_is_always_https

## Review triage
- claude-diff r1: 3 findings
- claude-diff r1 F1 TFactory sends its GITHUB_TOKEN through GIT_ASKPASS to any git_url host, over http too, so an http clone URL can carry it in clear => deferred: #1810
- claude-diff r1 F2 the github.com-stays-https rule compares the raw netloc, so http://github.com, a mixed-case host or a port gives an http clone URL => fixed (ca6b6bb)
- claude-diff r1 F3 userinfo in the base URL reaches the clone URL => fixed (ca6b6bb)

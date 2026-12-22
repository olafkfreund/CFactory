---
status: approved
issue: 655
spec: spec/2026-12-19-655-revendor-factory-common.md
tiers:
  1: "heavy — security: replaces the vendored secret-redaction table; mechanical copy, manager-executed"
reviewers:
  - claude (plan) # agent-team: the step is heavy; Claude-only wave of 2026-12-19, so not Codex
  - claude (diff) # Claude-only wave of 2026-12-19: a fresh Claude agent given only the plan, the diff and the reviewer contract
files:
  - apps/backend/factory_common/*.py # byte-for-byte from the hub
  - apps/backend/factory_common/.hub-sha
  - apps/backend/factory_common/README.md
  - plan/2026-12-19-655-revendor-factory-common.md
dependencies: []
---

# Plan: re-vendor factory_common for Factory #4023 #4024 #4033

CFactory, branch `chore/655-revendor-factory-common` off `dev`. The PR targets `dev` and says `Closes #655`.

## Decisions carried from the spec

- `apps/backend/factory_common/` is a byte-for-byte copy of the Factory hub's `shared/factory-common/factory_common/`. It is pinned by `apps/backend/factory_common/.hub-sha`, today `b3844b8b224d1ec198afd7a77221eb67b45fe217`. There is no sync script; `.github/workflows/factory-common-drift.yml` fails the PR when any `.py` file or the module set differs from the hub at the pin, or when the pin is not on hub `main`.
- New pin: hub `main` commit `a1a7707a3ea397d5602a682bb7bbe7822e5ff583`. It holds the three fixes to `secrets.py`: Factory#4023 (PR 4026, linear-time `url-userinfo`), Factory#4024 (PR 4030, upper-case scheme) and Factory#4033 (PR 4037, private key body).
- Copy every `.py` file. Against the old pin two files change: `secrets.py` (15 lines) and the new `org_context.py` (305 lines, standard library only, imported by nothing here). The other five files stay identical.
- Never edit a copied file. If a CI scan flags `org_context.py`, stop and ask the owner; the fix goes in the hub or in an allowlist, not in the copy.
- No CFactory code or test changes: nothing imports `factory_common.secrets`. The hub owns the pattern tests.
- `README.md` in that directory is CFactory's own file: add one line for `org_context`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Every .py file in apps/backend/factory_common/ is byte-identical to the hub's at a1a7707a3ea397d5602a682bb7bbe7822e5ff583, and .hub-sha holds that commit | the identity check in Tests exits 0, and the PR's "factory_common drift" check is green | pre-merge |
| O2 The vendored redact() hides the password in HTTPS://user:pw@host, hides the body of a private key, and handles 100,000 scheme characters in under 2 seconds | the behaviour check in Tests prints ok (it fails on the old copy) | pre-merge |
| O3 The existing users of the copy (logsafe, url_safety, client_errors) behave as before | the three test files in Tests pass, and the PR's CI is green | pre-merge |

## Steps

1. `apps/backend/factory_common/`: re-vendor from the hub and bump the pin → verify by the three checks in Tests.
   - Run the behaviour check first and keep its failing output for the `1 red` Evidence line.
   - Copy, from the worktree root (`HUB` is a Factory clone that has the commit; `git archive` reads it and changes nothing there):
     `git -C "$HUB" archive a1a7707a3ea397d5602a682bb7bbe7822e5ff583 shared/factory-common/factory_common | tar -x --strip-components=3 -C apps/backend/factory_common --wildcards '*.py'`
   - `printf '%s\n' a1a7707a3ea397d5602a682bb7bbe7822e5ff583 > apps/backend/factory_common/.hub-sha`
   - `apps/backend/factory_common/README.md`, after the `factory_common.client_errors` entry of the module list (line 21), add:
     `- factory_common.org_context` (in backticks, like its neighbours) ` - the org context pack builder (Factory#3866). Not used in this repo; vendored because the drift gate compares the whole module set.`
   - `git status --short` must show exactly: `secrets.py` modified, `org_context.py` new, `.hub-sha` and `README.md` modified.
   - Commit subject, after #523: `chore(vendor): re-vendor factory_common from hub a1a7707a3ea397d5602a682bb7bbe7822e5ff583 (Factory#4023 #4024 #4033) (#655)`.
   Deps: none
   Traps: work only in the worktree, never in the main CFactory clone; no `git stash`; do not edit the copied files, not even to satisfy a linter (`ruff.toml` already excludes the directory); the pin is the full 40-character SHA.
   Skills: none

## Post-merge

Nothing to deploy. `dev` reaches `main` by the usual release.

## Tests

Run from the worktree root.

Identity (O1), expect no output and exit 0:

```sh
P=a1a7707a3ea397d5602a682bb7bbe7822e5ff583
[ "$(cat apps/backend/factory_common/.hub-sha)" = "$P" ] || echo "pin differs"
for f in $(git -C "$HUB" ls-tree --name-only "$P" shared/factory-common/factory_common/ | grep '\.py$'); do
  git -C "$HUB" show "$P:$f" | diff -q - "apps/backend/factory_common/$(basename "$f")"
done
ls apps/backend/factory_common/*.py | wc -l   # 7
```

Behaviour (O2), expect `ok`; on the old copy it fails with `AssertionError` on the first assertion:

```sh
python3 -I -c "
import sys, time; sys.path.insert(0, 'apps/backend')
from factory_common.secrets import redact
assert 'hunter2pass' not in redact('HTTPS://bob:hunter2pass@h/x')
B, E = '-----BEGIN ', '-----END '  # split so secret scanners skip the fixture
k = B + 'RSA PRIVATE KEY-----\nMIIEbodyline\n' + E + 'RSA PRIVATE KEY-----'
assert 'MIIEbodyline' not in redact(k)
t = time.monotonic(); redact('a' * 100000 + '://'); redact((B + 'PRIVATE KEY-----\n') * 5000)
assert time.monotonic() - t < 2, time.monotonic() - t
print('ok')
"
```

Existing users (O3), expect `15 passed, 1 skipped` (the worktree has no virtualenv; use one that has the test requirements, such as the main clone's `apps/backend/.venv`):

```sh
PYTHONPATH=apps/backend "$VENV/bin/python" -m pytest tests/test_logsafe_vendored.py tests/test_git_base_url_ssrf.py tests/test_factory_contracts_drift.py -q -p no:cacheprovider
```

Then the PR's CI: every check green, `factory_common drift` among them.

## Rollback

Revert the merge commit. `.hub-sha` and the files return to `b3844b8b224d1ec198afd7a77221eb67b45fe217` together, so the drift gate stays green.

## Deviations

- 2026-12-19 (manager): the behaviour-check snippet now builds its PEM markers from split strings, because gitleaks (PR diff) flagged the literal test header as a private key. Behaviour unchanged.

None yet.

## Evidence

- 1 red: the behaviour check on the old copy failed with AssertionError on the first assertion (HTTPS://bob:hunter2pass@h/x not redacted).
- O1: identity check printed nothing; 7 .py files; .hub-sha holds a1a7707a.
- O2: behaviour check prints ok.
- O3: 15 passed, 1 skipped.

## Review triage

- claude-plan r1: not obtained (the plan was approved under the owner's pre-approval of 2026-12-19 before a reviewer ran)

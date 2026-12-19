---
status: approved
issue: 655
intent: intent/2026-12-19-655-revendor-factory-common.md
---

# Spec: re-vendor factory_common for Factory #4023 #4024 #4033

## Design

The same procedure as #474 and #523. There is no sync script: the procedure is in `apps/backend/factory_common/README.md` ("land the change in the hub first, then re-vendor here and bump `.hub-sha`"), and `.github/workflows/factory-common-drift.yml` enforces it.

1. Target pin: hub `main` commit `a1a7707a3ea397d5602a682bb7bbe7822e5ff583` (the merge of Factory PR 4037, the newest commit that touches `shared/factory-common/`). It contains PR 4026 (`85d91be0`), PR 4030 (`9220ef3d`) and PR 4037.
2. Copy every `.py` file of the hub's `shared/factory-common/factory_common/` at that commit over `apps/backend/factory_common/`. Against the current pin this changes two files:
   - `secrets.py`: the `url-userinfo` and `private-key-block` patterns (15 lines);
   - `org_context.py`: new, 305 lines, standard library only, imports `factory_common.secrets`. Nothing in CFactory imports it and the hub's `__init__.py` does not import it, so it is inert here.
3. Write the commit SHA to `apps/backend/factory_common/.hub-sha`.
4. Add one line for `org_context` to the module list in `apps/backend/factory_common/README.md` (the README is CFactory's own file; the gate compares `.py` files only).

No CFactory code changes: nothing imports `factory_common.secrets`.

## Alternatives rejected

- Pin to the commit of PR 4030 and leave #4033 out: the private-key fix is merged on hub `main`, and a second re-vendor would follow at once.
- Copy only `secrets.py`: the drift gate fails on a module set that differs from the hub's.
- Leave `org_context.py` out through an exclusion in the gate: changes a security gate to avoid 305 inert lines.
- Edit the patterns in place: forbidden by the README, and the gate would fail.
- Add a CFactory test of the secret patterns: the hub owns and tests them; byte identity is what CFactory must prove.

## Risks

- `redact()` now replaces a whole private key block, to the end of the text when the footer is missing. No CFactory caller, so no effect today; a future caller gets the hub's behaviour.
- `org_context.py` is new code in the backend import root. It is not imported, and `ruff.toml` excludes `apps/backend/factory_common/`. Another CI scan (security-lint, banned constructs, CodeQL) could flag it; the fix then belongs in the hub, or in an allowlist entry that the owner approves, not in the copy.
- The hub moves on before the merge: the pin stays valid, because any commit on hub `main` passes the gate.

## Verification

- O1: the `factory_common drift` workflow is green on the PR; locally, `diff` of each `.py` file against `git show a1a7707a…:shared/factory-common/factory_common/<file>` is empty and `.hub-sha` holds the SHA.
- O2: a one-off Python check asserts the three behaviours against the vendored copy. It fails on the current copy (the upper-case scheme assertion) and passes after the copy.
- O3: `tests/test_logsafe_vendored.py`, `tests/test_git_base_url_ssrf.py` and `tests/test_factory_contracts_drift.py` pass, and the PR's CI is green.

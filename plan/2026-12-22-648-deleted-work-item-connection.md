---
status: approved
issue: 648
spec: spec/2026-12-22-648-deleted-work-item-connection.md
tiers:
  1: "heavy — the duplicate-issue guard: decides when a pending attempt may be cleared or re-pinned"
  2: "light — a recorded model run with no code change, checked by CI"
  3: "light — a few guide sentences"
reviewers:
  - codex (plan) # step 1 is heavy
  - codex (diff) # owner: the PR may merge after a clean Codex diff review and green CI
files:
  - intent/2026-12-22-648-deleted-work-item-connection.md
  - spec/2026-12-22-648-deleted-work-item-connection.md
  - plan/2026-12-22-648-deleted-work-item-connection.md
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_ops.py # one comment
  - tests/test_status_writeback.py
  - docs/guides/github-card-sync.md
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: free a card whose pinned work-item connection was deleted

A card with a pending issue create on a mixed connection stays
`409 target_locked` after the pinned work-item connection is detached and
deleted, because the lookup finds the repository, resolves another tracker and
reports "changed". Fix: the lookup checks that the pinned `connection_id` still
exists for every pin, so it reports not-found and the existing #646 release
applies.

Approved decisions:

- A deleted work-item connection is a deleted target (intent 1a).
- No in-place re-pin: the card is freed only by a REST `PATCH` to another
  repository (intent 2a). Same work-item project on the same host keeps the
  attempt (re-pin); any other move, or a write that also names `issue_ref`,
  clears it.
- While the pinned connection exists (detached or changed) the card stays
  locked. MCP stays refused. Sync never clears the attempt.
- "Same host" is the #646 pin fingerprint, which keeps the URL's letter case.
  A host re-created in another case releases; #646 spec D6 accepts that. The
  identity rule and the stored pin are not changed; the guide warns.
- No schema change, no new endpoint, no change to grant checks.

Work in a checkout of branch `fix/648-unresolved-work-item-side` (base `dev`).
`$W` is its root. Test venv, outside the repo:

```sh
V=$(mktemp -d)/venv
uv venv --python 3.13 $V
uv pip install --python $V/bin/python -r apps/backend/requirements.txt \
  -r tests/requirements-test.txt "authlib<1.10" pytest-xdist
```

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a REST PATCH moves the card after the pinned work-item connection is deleted, keeping or clearing the attempt by the #646 rule | the two new tests of step 1 | pre-merge |
| O2 the card stays locked while the pinned connection still exists | the detached assertion in the release test and test_retarget_stays_locked_when_pinned_target_changed | pre-merge |
| O3 sync alone never clears the attempt or opens a second issue, and MCP still answers target_locked | the sync and MCP assertions in the release test | pre-merge |

## Steps

1. `tests/test_status_writeback.py`, then `apps/backend/cfactory/cards.py` and
   `card_ops.py`, one commit.

   Tests, added after
   `test_rest_retarget_releases_attempt_when_pinned_connection_is_deleted`
   (about line 741; add `import base64`). Helper
   `_lost_mixed_create(board, key, monkeypatch)`:
   - monkeypatch `cards.get_settings` and `github_sync.get_settings` to
     `Settings(github_token=_PROVIDER_TOKEN, github_repo="acme/widgets",
     credential_key=f"v1:{base64.b64encode(b'k7' * 16).decode()}")`;
   - `work = store.create_connection(GitConnectionCreate(provider="github",
     base_url="https://pinned.test"))`, then
     `store.set_connection_credential(work.id, "fake-work-key")`;
   - `code = store.create_connection(GitConnectionCreate(provider="github",
     work_item_connection_id=work.id))`;
   - a repository on `code` with `project="acme/code"`,
     `work_item_project="acme/one"`, and a card on it;
   - lose the create with a 504 transport, as `_lost_create` does, and assert
     the pin's `(connection_id, repository_id) == (work.id, repository.id)`.

   (a) `test_rest_retarget_releases_attempt_when_pinned_work_item_connection_is_deleted`,
   in this order, asserting `_create_attempt` is unchanged after each PATCH and
   MCP call before the last:
   - second repository on `code` (`project="acme/two"`,
     `work_item_project="acme/other"`);
   - `store.update_connection(code.id,
     GitConnectionUpdate(work_item_connection_id=None))`: PATCH
     `repository_id: second.id` is `_locked` (O2);
   - `store.delete_connection(work.id)`: PATCH `issue_ref: "acme/one#5"` alone
     is `_locked`; PATCH `repository_id: <the pinned repository>` is not a
     move and answers 200 with the attempt unchanged (2a);
   - the MCP `cfactory_update_card` call of
     `test_mcp_retarget_stays_locked_when_pinned_repository_is_deleted` with
     `repository_id: second.id` answers `target_locked` (O3);
   - `_age_create_attempt`, snapshot `_create_attempt`, then
     `github_sync.sync_card` with a transport that records methods: `ok` is
     false, no `POST`, and the attempt equals the snapshot (O3);
   - PATCH `repository_id: second.id` answers 200 with that `repository_id`,
     and `_create_attempt` is `(None, None, None)` (O1).

   (b) `test_rest_retarget_repins_attempt_when_pinned_work_item_connection_is_recreated`:
   - detach and delete `work`; create a new `github` connection at
     `https://pinned.test` with a credential (assert its id differs), and a
     repository on it with `project="Acme/One"`;
   - PATCH `repository_id` to it: 200 with that `repository_id`, attempt id
     and started time kept, the pin's `connection_id` is the new one and
     `project` is `Acme/One`;
   - age the attempt and sync with a handler that returns the issue carrying
     the attempt marker (as in `test_rest_retarget_repins_attempt_for_the_same_project`):
     no `POST`, `issue_ref` is `Acme/One#17`.

   Run (a) and (b) before the code change and keep the failing output: both
   must fail with `409 target_locked`, (a) on its last PATCH and (b) on its
   move.

   Code. In `cards.py`, `git_target_for_issue_create` (about line 2063), move
   the existing connection check above the branch:

   ```python
   settings = settings or get_settings()
   if pinned.connection_id is not None:
       self.connection(pinned.connection_id)  # deleted is not "changed" (#648)
   if pinned.repository_id is None:
       target = self._environment_git_target(...)
   ```

   In `card_ops.py`, `_pinned_target_gone` (about line 650): the comment
   becomes `# the target exists but changed: it can be changed back`.

   Verify:
   `HOME=$(mktemp -d) PYTHONPATH=apps/backend $V/bin/python -m pytest -q -p no:cacheprovider -n 8 tests/test_status_writeback.py tests/test_card_access.py tests/test_git_mixed_resolution.py tests/test_git_mixed_tenant.py`
   all pass.
   Deps: none
   Traps: `_lost_create` and the board fixture have no `credential_key`, and a
   mixed work-item side never uses the environment token, so the helper needs
   both the key and the stored credential. Fake values must not look like
   tokens (gitleaks). New test functions need `-> None` and typed arguments.
   Skills: none

2. Refresh the card model evidence, after step 1 is committed:
   `PATH=$V/bin:$PATH factory verify run model-cfactory-card-lifecycle --note 'cards.py: a deleted pinned work-item connection is not found (CFactory#648); no lifecycle rule changed'`,
   then commit `verify/ledger.tsv` and `verify/history.tsv`. Verify:
   `PATH=$V/bin:$PATH HOME=$(mktemp -d) PYTHONPATH=apps/backend $V/bin/python -m pytest -q -p no:cacheprovider tests/test_card_lifecycle_model.py`
   passes, and so does
   `$V/bin/python -P -m factory_cli.verification check --root . --base-sha "$(git merge-base origin/dev HEAD)" --head-sha "$(git rev-parse HEAD)"`.
   Deps: 1
   Traps: `history.tsv` is append-only; never edit or drop a row. Any later
   change to a covered file (including by merging `dev`) makes the row stale:
   run this step again after merging. `factory` is the one installed in
   `$V/bin`, so it runs the model with the venv's `python3`.
   Skills: none

3. `docs/guides/github-card-sync.md`, the paragraph at about line 102
   ("If the card's repository or connection has been deleted"): say that this
   includes the work-item connection of a mixed connection (detach it, then
   delete it; while it exists the card stays locked); and that before moving,
   check the tracker and, if the issue exists, send `issue_ref` in the same
   `PATCH` with a `repository_id` that tracks that project; and to keep the
   host's letter case when re-creating a connection, or it counts as another
   host. Verify: read it; no emojis.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

None.

## Tests

From `$W`, after the last step and after merging `dev`:

```sh
PATH=$V/bin:$PATH HOME=$(mktemp -d) PYTHONPATH=apps/backend $V/bin/python -m pytest -q -p no:cacheprovider -n 8 tests/
PATH=$V/bin:$PATH $V/bin/python scripts/ratchet_lint.py --base origin/dev --package apps/backend --package scripts
PATH=$V/bin:$PATH $V/bin/python scripts/ratchet_lint.py --tool mypy --base origin/dev --package apps/backend --package scripts
$V/bin/ruff check --config ruff.toml apps/backend scripts
$V/bin/ruff format --check --config ruff.toml apps/backend scripts
python3 security-lint/security_lint.py .
```

All pass. The frontend is not touched.

## Rollback

Revert the code, test and guide changes. Do not revert `verify/`: history is
append-only, so run step 2 again on the reverted `cards.py` and commit the new
rows. No schema change. A revert restores the lock for later cards only: a card
already released or re-pinned keeps its new attempt fields and repository.

## Deviations

- Lint, format and ratchet were run on CI's scope, `apps/backend/cfactory` and
  `scripts`. The plan's `ruff` commands name `apps/backend`, which also covers
  vendored `runners/` files with findings this change does not touch.
- Step 3 was committed before step 2 ran. It touches no covered file.

## Evidence

Local, 2026-12-22, implemented by Claude Sonnet 5.6 (steps 1 to 3):

- Before the code change both new tests failed with `409 target_locked`: the
  release test on its last `PATCH`, the re-pin test on its move.
- After it, the step 1 files: 123 passed. Full `tests/`: 1910 passed, 1 skipped.
- `factory verify run model-cfactory-card-lifecycle`: holds;
  `tests/test_card_lifecycle_model.py`: 43 passed; ledger check passed.
- `ruff check` and `ruff format --check` (CI scope), ruff and mypy ratchets,
  security lint (1 allowlisted finding), `gitleaks` and `pre-commit`: passed.
- `dev` had no new commits when checked before the push.

## Review triage

- Plan review (Codex): folded in commit `1c32a67` before the approval.
- Diff review (Codex): not run by the implementer; the manager runs it before
  the merge.

## Evidence

## Review triage
- codex-plan r1: 6 findings
- codex-plan r1 F1 [blocker] the release test expected 409 for a PATCH naming the current repository, which is a no-op 200 => fixed (1c32a67)
- codex-plan r1 F2 [blocker] a host re-created in another letter case releases the attempt, so a duplicate is possible => rejected: the approved intent names the #646 rule, whose spec (D6) records this case as known and accepted; changing the identity rule leaves the intent. Spec risk and guide sentence added (1c32a67)
- codex-plan r1 F3 [blocker] the model pytest command had no import path => fixed (1c32a67)
- codex-plan r1 F4 the sync assertion did not check the attempt right after the sync => fixed (1c32a67)
- codex-plan r1 F5 rollback does not restore released cards => fixed (1c32a67)
- codex-plan r1 F6 the full-suite command did not put the venv tools on PATH => fixed (1c32a67)
- codex-plan r2: 2 findings
- codex-plan r2 F1 the new tests did not assert the returned repository_id => fixed (92d6c6e)
- codex-plan r2 F2 the guide wording implied a trailing slash matters => fixed (92d6c6e)

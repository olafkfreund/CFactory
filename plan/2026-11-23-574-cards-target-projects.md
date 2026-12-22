---
status: approved
issue: 574
spec: spec/2026-11-23-574-cards-target-projects.md
coders:
  A1: codex # owner: cheapest capable coder (gpt-6.2-sol); PR A steps A1-A5 in one resumed Codex session, in order
  A2: codex # same session
  A3: codex # same session
  A4: codex # same session
  A5: codex # same session
  B2: codex # PR B steps B2-B5 in one resumed Codex session, in order
  B3: codex # same session
  B4: codex # same session
  B5: codex # same session
tiers:
  A1: "heavy — secrets: a service key and a deployment-only URL"
  A2: "heavy — migration with data backfill that touches authorization"
  A3: "heavy — reconciler choosing credentials by host; wrong match binds the wrong repository"
  A4: "heavy — authorization on projects and repository reads"
  A5: "standard — frontend forms and navigation, with tests"
  A6: "light — documentation (manager)"
  B1: "light — byte-exact re-vendor of a merged hub change plus its pin (manager)"
  B2: "heavy — migration for intents and create attempts"
  B3: "heavy — writes to external issue trackers through the provider layer"
  B4: "heavy — human-gated, audited upstream action; concurrency of intents"
  B5: "heavy — idempotent issue create; duplicate prevention"
  B6: "light — documentation (manager)"
reviewers:
  - codex (plan) # agent-team default plan reviewer (two rounds held, cap reached)
  - claude (diff) # one diff review per PR; the steps are implemented by Codex
files:
  - apps/backend/runners/github/providers/** # PR B re-vendor only
  - .github/workflows/factory-github-drift.yml # PR B canonical pin
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/registry.py
  - apps/backend/cfactory/reconcile.py
  - apps/backend/cfactory/app.py
  - apps/backend/cfactory/git_connections.py
  - apps/backend/cfactory/git_config.py
  - apps/backend/cfactory/git_config_ops.py
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/github_sync.py
  - apps/backend/cfactory/issue_import.py
  - apps/backend/cfactory/audit.py # write-back audit kind, if needed
  - apps/backend/cfactory/projects.py
  - apps/backend/cfactory/routes_projects.py
  - apps/backend/cfactory/routes_cards.py
  - apps/backend/cfactory/routes_git_config.py
  - apps/backend/cfactory/mcp.py # grants on repository reads only; no write-back tool
  - apps/backend/migrations/versions/*_574_*.py
  - openapi.yaml
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/api-contract.json # regenerated
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/projectRoute.ts
  - apps/frontend-web/src/**/useDashboard.ts
  - apps/frontend-web/src/**/GitConnectionsPanel.tsx
  - apps/frontend-web/src/**/*.test.ts*
  - tests/test_registry.py
  - tests/test_reconcile.py
  - tests/test_status_writeback.py
  - tests/test_cards_api.py
  - tests/test_issue_import.py
  - tests/test_card_access.py
  - tests/test_git_providers.py
  - tests/test_git_config*.py # grants on repository reads
  - tests/test_notes_publication_store.py # single-head pin
  - tests/test_investigation_store.py # single-head test
  - docs/dev/environment-reference.md
  - docs/guides/token-gated-api.md
  - plan/2026-11-23-574-cards-target-projects.md
dependencies: []
---

# Plan: cards target registry projects; status reaches the issue

Builds on CFactory#575 (merged, `4814ce3`: `cards.project_id`, `access.py`
`CardAccess`, `grants.py`, deployment-only `CFACTORY_AIFACTORY_GRANTS_URL`)
and Factory#4008 (merged, `d29ed56`: `WorkItemProvider.reopen_issue`,
contract `card.project_id`). First merge `origin/dev` into this branch.
Paths under `apps/backend/cfactory/` and `apps/frontend-web/src/` unless
stated; line numbers read on the #575 tree. Stage named paths only, never
`git add -A` (AGENTS.md). Two pull requests (owner decision B17): PR A
(steps A1-A6) merges before PR B (steps B1-B6) starts.

Approved decisions (spec D1-D7, amendments B1-B15, owner decisions B16-B17):

- **Registry read.** `CFACTORY_AIFACTORY_REGISTRY` (`tenant=org_id:key`,
  secret, env only, `registry:read` keys) against the deployment-only
  `CFACTORY_AIFACTORY_GRANTS_URL`; `GET /api/orgs/{org}/registry?include_archived=true`;
  strict model of the real shape (repository `status` `ok|conflict|unresolved`;
  nullable `slug`, `team_id`, `default_branch`; returned `org_id` must match);
  per-tenant in-memory snapshot refreshed every 60 s; failure keeps the last
  snapshot (stale); no redirects; key never logged.
- **Reconciler.** Only `ok` repositories. Connection authority matches
  `instance` (host plus non-default port; GitHub api → github.com); the
  connection's segment-aligned mount prefix is stripped from `namespace`;
  more than one matching connection → ambiguous, no row. Creates missing rows
  bound to the project with `import_enabled=false` and `source=registry`;
  links unlinked rows; never overwrites a different link (conflict); no
  connection → `connect_required`; remote-less projects listed only.
- **Reads obey grants.** Projects, the dashboard's project list (from the
  projects endpoint, not connections) and repository reads
  (`list_git_connections`, `list_git_repositories`, REST and MCP) show only
  what the caller may see; unbound tenants unchanged.
- **Picker and lock.** Project → Repository selects; preselect `/p/<slug>`
  else the tenant default; once `issue_ref` is set (or a create attempt is
  unresolved, PR B), PATCH may neither change `repository_id` nor
  clear/replace `issue_ref` (409 `target_locked`, under the row lock).
- **Write-back (PR B).** A status change entering/leaving `done` on a card
  with an issue records an intent (`issue_state_wanted` + `issue_state_rev`)
  and writes nothing upstream. Only `POST /api/cards/{key}/actions/issue-state`
  (write scope, member on the project in grants mode, `identity_dep`
  attribution, HITL audit) applies it, through `git_providers.py`; clears
  only its own revision; MCP has no such tool. While an intent is pending the
  mirror neither overwrites status nor clears the sync error.
- **Lost response (PR B).** Attempt id, resolved target and start time are
  stored under the row lock before any network call; the body carries the
  attempt id; retries use the stored target and adopt only an exact attempt
  match after an exhaustive all-states search; otherwise no create and
  "possible duplicate" as the sync error.
- **Legacy cards.** Backfill only where `repository_id` is NULL and the
  code-repository path match is unique; `project_id` only where NULL; an
  admin-assigned project is never overwritten.
- **Import opt-out and schema guards.** All-disabled repositories poll
  nothing; the Git Connections row has the toggle; new columns are in the
  late-column guards with a boot test on an old schema.

## Steps — PR A

A1. Registry client (D1, B1). `config.py`: `aifactory_registry: SecretStr`
   (env `CFACTORY_AIFACTORY_REGISTRY`, frozen, `repr=False`), parsed with
   `_parse_grants_bindings`; malformed → startup error; bindings require
   `CFACTORY_AIFACTORY_GRANTS_URL` (`_validate_grants_url`);
   `registry_binding(tenant)`. `registry.py` (new): strict models with B1's
   types; `fetch_registry` following `grants.py` (`follow_redirects=False`,
   5 s, generic log line, org id check); snapshot store; `registry_projects`
   refreshes when older than 60 s. `app.py:118-132`: a lifespan task
   refreshing every bound tenant every 60 s, cancelled with the others.
   → verify by `tests/test_registry.py` with a real-shaped snapshot (`ok`,
   `conflict`, `unresolved`, null slug/team/branch, a remote-less project):
   parses; extra field or wrong org id rejected; redirect not followed;
   failure keeps snapshot, marks stale; key absent from logs and
   `repr(settings)`; `PUT /api/services/aifactory` does not move requests.

A2. Migration A (B3, B14, B15) after head `c42a1e7b9d55`:
   `git_repository.import_enabled` (not null, default true) and
   `git_repository.source` (`manual`|`registry`, default `manual`), both in
   `_LATE_REPOSITORY_COLUMNS`; the B3 backfill (cards with
   `repository_id IS NULL` and `issue_ref`: unique same-tenant code
   repository whose `project` equals the ref path; `project_id` only where
   NULL; with a different existing `project_id`, set `repository_id` only if
   that repository's `aifactory_project_id` equals it). Single-head tests
   move (`tests/test_notes_publication_store.py:98`,
   `tests/test_investigation_store.py:123`).
   → verify by migration tests (unique match, ambiguous skipped, other tenant
   never matched, admin-assigned project kept) and a boot test against a
   pre-migration SQLite schema.

A3. Reconciler (D2, B1, B2, B10), new `reconcile.py`, after each successful
   refresh. `git_config.py` helper giving a connection's authority and mount
   prefix (GitHub `api.github.com` → `github.com`; GHE authority with port,
   `/api/v3` removed; GitLab authority with port, `/api/v4` removed, prefix
   kept); repository path = `namespace` minus the segment-aligned prefix;
   ambiguity → reported, no row; create (`import_enabled=false`,
   `source=registry`) / link / conflict. `issue_import.py:749-756` polls
   only enabled rows and nothing when all are disabled.
   `routes_git_config.py` repository PATCH accepts `import_enabled` (org
   admin in grants mode).
   → verify by `tests/test_reconcile.py` (github.com; GHE with port and
   `/api/v3`; GitLab mount prefix in `namespace`; two connections on one host
   → ambiguous; create/link/conflict/`connect_required`; `conflict` and
   `unresolved` skipped; archived keeps rows; second run no-op) and
   `tests/test_issue_import.py` (disabled not polled; all-disabled polls
   nothing).

A4. Reads and target lock (D3, D4 server, B7, B8, B11). `projects.py` and
   `routes_projects.py` merge registry projects (null slug → derived) with
   hand rows whose project is absent from the registry (`registry: false`),
   filtered by `CardAccess.project_visible`; `resolve` resolves registry
   slugs. `git_config_ops.list_git_connections` and `list_git_repositories`
   filter repositories by `project_visible` in grants mode (REST and MCP).
   `card_ops.py` `update_card` (443-465): with `issue_ref` set, a
   `repository_id` change or a cleared/replaced `issue_ref` → 409
   `target_locked`, checked under the row lock before any upstream call.
   → verify by tests: bound tenant lists registry projects (repositories,
   `connect_required`, archived, remote-less); unbound unchanged; grants mode
   filters projects and repository reads (REST and MCP) for a caller without
   the grant; lock 409 for both cases with no upstream call, tenant and
   grants mode.

A5. Frontend A (D4, B8, B10). `api.ts` write types gain `repository_id`;
   projects type gains the D3 fields; `useDashboard.ts:207-224` takes
   projects and slugs from the projects endpoint; `BacklogView.tsx`
   `CardForm` Project → Repository selects (create and edit), preselected
   from `projectRoute.ts`, read-only once `issue_ref` is set;
   `GitConnectionsPanel.tsx` registry project select when bound and the
   per-repository import toggle; `openapi.yaml` and regenerated
   `api-contract.json` (`scripts/dump_api_contract.py`).
   → verify by `npm test`, `tsc` and lint in `apps/frontend-web` with new
   cases (preselect from URL, locked after issue, payload carries
   `repository_id`, navigation lists a remote-less registry project, import
   toggle) and `dump_api_contract.py --check`.

A6. Docs A (manager): `docs/dev/environment-reference.md`
   (`CFACTORY_AIFACTORY_REGISTRY`; the grants URL also serves the registry),
   `docs/guides/token-gated-api.md` (registry key scope), import enablement
   for auto-added repositories. → verify by reading.

## Steps — PR B (after PR A merges)

B1. Re-vendor (manager): `shared/factory-github/providers/` at Factory
   `d29ed56` byte-exact into `apps/backend/runners/github/providers/`; bump
   `.github/workflows/factory-github-drift.yml:37` to that commit.
   → verify by `diff -r` (no output) and the drift checker.

B2. Migration B (B12, B13): card columns `issue_state_wanted` (string 8),
   `issue_state_rev` (int, default 0), `issue_create_attempt` (string 36),
   `issue_create_target` (string 512), `issue_create_started_at`
   (datetime); all nullable except the revision; not serialised (contract
   unchanged); in `_LATE_COLUMNS`. → verify by migration and boot tests.

B3. Provider layer (B4): `close_issue`/`reopen_issue` on
   `git_providers.py`'s `IssueProvider` (111), its HTTP GitHub adapter (272)
   and the GitLab path `build_provider` (979) builds, delegating to the
   re-vendored providers where it already does. → verify by
   `tests/test_git_providers.py` through `build_provider` with recorded
   transports (exact method, path, body; error contract).

B4. Intents and the confirm action (D5, B5, B12, B16). `card_ops.py`
   `update_card`: entering/leaving `done` on a card with `issue_ref` sets
   `issue_state_wanted` and increments `issue_state_rev` in the same
   transaction; no upstream call. New `POST
   /api/cards/{key}/actions/issue-state` in `routes_cards.py` (write scope,
   `card_access_dep` member, `identity_dep`, `audit_dep`): reads the intent
   and revision under the row lock, fetches the provider state, closes or
   reopens unless it already matches, records the audit entry (actor, card,
   issue, action, result), clears the intent only if the revision is
   unchanged; failure → `github_sync_error`, intent kept. The mirror
   (`github_sync.py:256-272`) leaves status and the sync error alone while an
   intent is pending. No MCP tool. Frontend: a confirm button on cards with a
   pending intent ("Close issue on <provider>?" / "Reopen issue?").
   → verify by `tests/test_status_writeback.py`: moving to done makes no
   upstream call; the action closes and audits; reopen; matching state makes
   no write and clears; failure keeps the intent; two overlapping intents —
   a late delivery of the older one does not clear the newer; mirror does not
   overwrite while pending; MCP move records the intent only; caller without
   member gets 404/403 per #575; unsupported provider → error. Frontend
   test for the confirm button.

B5. Lost-response-safe create (D6, B6, B13), `github_sync.py:194`: under the
   row lock store attempt id, resolved target and start time before any
   network call; the issue body carries the attempt id; while an attempt is
   unresolved the target is locked (A4's 409); a retry uses the stored
   target, searches all states exhaustively for the exact attempt id and
   adopts exactly one match; if the listing is capped or since-filtered
   (`git_providers.py:398-415`, GitLab one page), no create and "possible
   duplicate: check the issue tracker". → verify by tests: lost response
   adopts; partial listing refuses; another tenant's issue for the same
   card key is never adopted; retarget refused while unresolved.

B6. Docs B (manager): the confirm step and that only it writes upstream;
   the "possible duplicate" error. → verify by reading.

## Tests

Per PR: step checks, the full backend suite (`PYTHONPATH=apps/backend pytest
-q`), the ratchets (`scripts/ratchet_lint.py`, ruff and mypy), the
planning-card conformance check, frontend tests/tsc/lint, and
`dump_api_contract.py --check`.

## Rollback

PR A: unset `CFACTORY_AIFACTORY_REGISTRY` first (no reconciler; projects as
before). For a code revert, disable polling on `source=registry` rows,
delete only those with no cards, keep referenced rows, then revert and
downgrade. PR B: revert and downgrade; pending intents are dropped (nothing
was written upstream without a confirmation).

## Plan review

Codex `gpt-6-luna` round 1: NOT READY, eight P1 and two P2 (B1-B10). Round
2: NOT READY, seven P1; six folded in as B11-B15, the seventh settled by the
owner (B16, confirm step) with the split into two PRs (B17). Review cap
reached; the per-PR diff reviews are the backstop.

## Deviations

Step A3: connections with a mount prefix are not reconciled (reported as unsupported_mount_prefix), because the existing clone and API URL builders drop or repeat the prefix (git_config.py:378); fixing them is CFactory#626.

Step A4: git-config read also filtered (diff review)

Step A5 (manager decision): with an empty projects response the
add-repository form keeps its free-text field (no registry project to pick,
so no binding flag is added). Repository reasons are shown in Backlog and
Git Connections only; Project Settings (App.tsx) is unchanged.

Step B4: pending intents are served by GET /api/tenants/{tenant}/cards/issue-state-pending, not as a Card field, because the hub planning-card schema rejects undeclared fields (manager decision).

Step B4: the pending list has an MCP twin (cfactory_list_pending_issue_states); the confirm action is exempt from board REST/MCP parity in tests/test_board_parity.py (spec B16); the Kanban board (cards.ts, PlanningBoard.tsx) shows the confirm button too (manager decision).

Step B5: a complete listing with no match, or a definite 4xx create error, re-creates instead of failing closed; a person can resolve an unresolved attempt by setting issue_ref (manager decision); recovery waits 120 s after an attempt starts, so another replica's in-flight create is not duplicated.

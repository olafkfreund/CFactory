---
status: draft
issue: 574
spec: spec/2026-11-23-574-cards-target-projects.md
coders:
  2: codex # owner: cheapest capable coder (gpt-6.2-sol); steps 2-7 in one resumed Codex session, in order, to keep its cache warm
  3: codex # same session
  4: codex # same session
  5: codex # same session
  6: codex # same session
  7: codex # same session
tiers:
  1: "light — byte-exact re-vendor of a merged hub change, drift gate is the check (manager)"
  2: "heavy — secrets: a service key and a deployment-only URL"
  3: "heavy — migration with data backfill"
  4: "standard — reconciler writing repository rows, with tests"
  5: "standard — projects response, with tests"
  6: "heavy — writes to external issue trackers; idempotency and loop safety"
  7: "standard — frontend forms, with tests"
  8: "light — documentation (manager)"
reviewers:
  - codex (plan) # agent-team default plan reviewer
  - claude (diff) # steps 2-7 are implemented by Codex
files:
  - apps/backend/runners/github/providers/** # re-vendor only
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/registry.py
  - apps/backend/cfactory/reconcile.py
  - apps/backend/cfactory/app.py
  - apps/backend/cfactory/git_connections.py
  - apps/backend/cfactory/git_config.py
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/github_sync.py
  - apps/backend/cfactory/issue_import.py
  - apps/backend/cfactory/mcp.py # status write-back on MCP update/move
  - apps/backend/cfactory/projects.py
  - apps/backend/cfactory/routes_projects.py
  - apps/backend/cfactory/routes_cards.py
  - apps/backend/cfactory/routes_git_config.py
  - apps/backend/migrations/versions/*_574_*.py
  - openapi.yaml
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/api-contract.json # regenerated
  - apps/frontend-web/src/BacklogView.tsx
  - apps/frontend-web/src/CardParts.tsx
  - apps/frontend-web/src/projectRoute.ts
  - apps/frontend-web/src/**/GitConnectionsPanel.tsx
  - apps/frontend-web/src/**/*.test.ts*
  - tests/test_registry.py
  - tests/test_reconcile.py
  - tests/test_status_writeback.py
  - tests/test_cards_api.py
  - tests/test_issue_import.py
  - tests/test_card_access.py
  - tests/test_notes_publication_store.py # single-head pin
  - docs/dev/environment-reference.md
  - docs/guides/token-gated-api.md
  - plan/2026-11-23-574-cards-target-projects.md
dependencies: []
---

# Plan: cards target registry projects; status reaches the issue

Builds on CFactory#575 (PR #624: `cards.project_id`, `access.py`
`CardAccess`, `grants.py`, deployment-only `CFACTORY_AIFACTORY_GRANTS_URL`)
and Factory#4008 (PR #4009: `WorkItemProvider.reopen_issue`, contract
`card.project_id`). Before step 1, merge `origin/dev` (with #624) into this
branch. Paths under `apps/backend/cfactory/` and `apps/frontend-web/src/`
unless stated; line numbers read on the #575 tree.

Approved decisions (spec D1-D7):

- **Registry read.** `CFACTORY_AIFACTORY_REGISTRY` (`tenant=org_id:key`,
  secret, env only, `registry:read` keys) against the deployment-only
  `CFACTORY_AIFACTORY_GRANTS_URL`; `GET /api/orgs/{org}/registry?include_archived=true`;
  strict model; per-tenant in-memory snapshot refreshed every 60 s by one
  lifespan task; failure keeps the last snapshot (stale), never errors cards;
  no redirects; key never logged.
- **Reconciler.** Match registry repositories (`provider`, `instance`,
  `namespace`) to tenant git connections by web host (GitHub api → github.com;
  GHE/GitLab authority with port, API suffix removed, mount prefix kept);
  create missing `git_repository` rows bound to the project with
  `import_enabled=false`; link unlinked rows; never overwrite a different
  link (report conflict); no connection → `connect_required`.
- **Projects response.** Registry projects (with repositories, archived,
  `connect_required`) plus unlinked hand rows (`registry: false`), filtered by
  `CardAccess.project_visible`; unchanged without a binding.
- **Picker and lock.** Project → Repository selects on create/edit;
  preselect `/p/<slug>` else tenant default; edit locked once `issue_ref` is
  set; server-side PATCH `repository_id` on a card with `issue_ref` → 409
  `target_locked`; Git Connections picks registry projects when bound.
- **Status write-back.** User writes moving into `done` close the issue, out
  of `done` reopen it; mirror updates never write back; skip when provider
  state already matches; after commit; failure → `github_sync_error`, retried
  by `:sync`; no rollback; unsupported provider → sync error.
- **Lost-response safety.** `issue_create_started_at` before `create_issue`;
  retries first adopt an issue created since then carrying the card marker.
- **Legacy cards.** Migration sets `repository_id`/`project_id` from a unique
  `issue_ref` repository match in the tenant.

## Steps

1. Re-vendor (manager), after Factory#4009 merges: copy
   `shared/factory-github/providers/` byte-exact into
   `apps/backend/runners/github/providers/`.
   → verify by `diff -r` (no output) and the drift workflow's checker.
   Traps: never reformat vendored files.

2. Registry client (D1).
   - `config.py`: `aifactory_registry: SecretStr` (env
     `CFACTORY_AIFACTORY_REGISTRY`, frozen, `repr=False`), parsed with the
     grants parser (`_parse_grants_bindings`); malformed → startup error;
     bindings require `CFACTORY_AIFACTORY_GRANTS_URL` (reuse
     `_validate_grants_url`). `registry_binding(tenant)`.
   - `registry.py` (new): strict models (`extra=forbid`) for the response;
     `fetch_registry(settings, tenant, transport=None)` via the HTTP adapter
     pattern of `grants.py` (`follow_redirects=False`, 5 s); snapshot store
     `{tenant: (fetched_at, projects, stale)}`; `registry_projects(tenant)`
     refreshes when older than 60 s; failures keep the snapshot, set
     `stale`, log a generic line.
   - `app.py:118-132`: one lifespan task refreshing every bound tenant every
     60 s, cancelled with the others when the app stops.
   → verify by `tests/test_registry.py`: strict model rejects extra/wrong
   types; redirect not followed; failure keeps snapshot and marks stale;
   key absent from logs and `repr(settings)`; URL edits through
   `PUT /api/services/aifactory` do not move the request.
   Traps: never `aifactory_api_url`; never put the key in logs.

3. Migration (D2 column, D6 column, D7) after the current head (#575's
   `c42a1e7b9d55`):
   - `git_repository.import_enabled` boolean not null, server default true
     (existing rows true); `GitRepositoryRow`/model field.
   - `cards.issue_create_started_at` nullable datetime; `CardRow` only, not
     serialised on the card (contract unchanged).
   - Backfill: for cards with `repository_id IS NULL` and `issue_ref` set,
     set `repository_id` and `project_id` from the single `git_repository`
     row in the same tenant whose `project` equals the ref's path (part
     before `#`); skip ambiguous or missing matches.
   - Single-head pin `tests/test_notes_publication_store.py:98` moves.
   → verify by migration tests (backfill unique match, ambiguous skipped,
   other tenant never matched) and `tests/test_cards_api.py`.
   Traps: check real column names; `_LATE_COLUMNS` (`cards.py:640`) gets
   the new card column for SQLite compatibility.

4. Reconciler (D2), new `reconcile.py`, called after each successful
   refresh: web-host derivation in `git_config.py` (new helper beside
   `clone_url`, keeping a GitLab mount prefix); create/link/conflict per
   spec; `issue_import.py:749` polls only `import_enabled` rows;
   `routes_git_config.py` repository PATCH accepts `import_enabled` (org
   admin in grants mode, as other mutations).
   → verify by `tests/test_reconcile.py`: github.com, GHE with port and
   `/api/v3`, GitLab self-hosted with mount prefix; create (import off),
   link, conflict reported, no connection → `connect_required`; archived
   project creates nothing new but keeps rows; a second run is a no-op;
   `tests/test_issue_import.py`: disabled rows are not polled.
   Traps: never delete or edit other fields; tenant boundary on every query.

5. Projects response (D3): `projects.py` and `routes_projects.py` merge
   registry projects for bound tenants (fields per spec) with unlinked hand
   rows; slugs from the registry; `CardAccess.project_visible` filter;
   `resolve` resolves registry slugs.
   → verify by tests: bound tenant lists registry projects with
   repositories and `connect_required`; archived flagged; unbound tenant
   unchanged (existing tests untouched); grants mode filters; stale snapshot
   still served.

6. Target lock, write-back, lost-response (D4 server, D5, D6):
   - `card_ops.py` PATCH: `repository_id` change on a card with `issue_ref`
     → 409 `target_locked` before any upstream call.
   - `github_sync.py`: `write_back_status(card, previous_status, ...)`
     called from user write paths only (REST PATCH/move in `card_ops.py`,
     MCP update/move in `mcp.py`), after commit; close when entering `done`,
     reopen when leaving it; fetch current state first and skip when it
     matches; `NotImplementedError`/False/exception → `github_sync_error`;
     the mirror path (`github_sync.py` mirror updates) never calls it;
     `:sync` retries a pending write-back.
   - Lost response (`github_sync.py:194` create): set
     `issue_create_started_at` before `create_issue`; on a retry with it set,
     `fetch_issues` since that time and adopt the one whose body carries the
     card marker (`_issue_body`); clear once a ref is stored.
   → verify by `tests/test_status_writeback.py` with fake providers:
   done closes, reopen on leaving done, mirror update makes no call,
   already-matching state makes no write, failure sets the error and `:sync`
   retries, unsupported provider → error; target lock 409 (tenant and grants
   mode) with no upstream call; lost response adopts instead of duplicating.
   Traps: never push title/description; no write-back from imports or the
   mirror; keep #575's destination checks.

7. Frontend (D4): `api.ts` write types gain `repository_id`; projects type
   gains the D3 fields; `BacklogView.tsx` `CardForm` Project → Repository
   selects (create and edit), preselected from `projectRoute.ts`, read-only
   once `issue_ref` is set; `GitConnectionsPanel.tsx` registry project select
   when the tenant is bound; regenerate `api-contract.json` with
   `scripts/dump_api_contract.py`; `openapi.yaml` for the new projects and
   PATCH fields.
   → verify by the frontend test suite (`npm test` in `apps/frontend-web`)
   with new cases (preselect from URL, locked after issue, payload carries
   `repository_id`), `tsc`, lint, and `dump_api_contract.py --check`.

8. Docs (manager): `docs/dev/environment-reference.md`
   (`CFACTORY_AIFACTORY_REGISTRY`; the grants URL now also serves the
   registry), `docs/guides/token-gated-api.md` (registry key scope), import
   enablement for auto-added repositories. → verify by reading.

## Tests

Step checks, then the full backend suite (`PYTHONPATH=apps/backend pytest
-q`), ruff/mypy ratchets (`scripts/ratchet_lint.py`), the planning-card
conformance check, frontend tests/tsc/lint, and `dump_api_contract.py
--check`.

## Rollback

Unset `CFACTORY_AIFACTORY_REGISTRY` (no reconciler, projects as before).
Revert the commits and downgrade the migration; reconciler-created
repository rows stay (harmless, import disabled) unless an admin deletes
them.

## Deviations

None yet.

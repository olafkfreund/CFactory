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
  1: "light — byte-exact re-vendor of a merged hub change plus its pin, drift gate is the check (manager)"
  2: "heavy — secrets: a service key and a deployment-only URL"
  3: "heavy — migration with data backfill that touches authorization"
  4: "heavy — reconciler choosing credentials by host; wrong match binds the wrong repository"
  5: "standard — projects response, with tests"
  6: "heavy — human-gated writes to external issue trackers; idempotency and loop safety"
  7: "standard — frontend forms and navigation, with tests"
  8: "light — documentation (manager)"
reviewers:
  - codex (plan) # agent-team default plan reviewer
  - claude (diff) # steps 2-7 are implemented by Codex
files:
  - apps/backend/runners/github/providers/** # re-vendor only
  - .github/workflows/factory-github-drift.yml # canonical pin
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/registry.py
  - apps/backend/cfactory/reconcile.py
  - apps/backend/cfactory/app.py
  - apps/backend/cfactory/git_connections.py
  - apps/backend/cfactory/git_config.py
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/github_sync.py
  - apps/backend/cfactory/issue_import.py
  - apps/backend/cfactory/audit.py # write-back audit entries, if a new action name is needed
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
  - tests/test_notes_publication_store.py # single-head pin
  - tests/test_investigation_store.py # single-head test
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
unless stated; line numbers read on the #575 tree. Stage named paths only,
never `git add -A` (AGENTS.md).

Approved decisions (spec D1-D7 with amendments B1-B10):

- **Registry read.** `CFACTORY_AIFACTORY_REGISTRY` (`tenant=org_id:key`,
  secret, env only, `registry:read` keys) against the deployment-only
  `CFACTORY_AIFACTORY_GRANTS_URL`; `GET /api/orgs/{org}/registry?include_archived=true`;
  strict model of the real shape (repository `status` `ok|conflict|unresolved`;
  nullable `slug`, `team_id`, `default_branch`; returned `org_id` must match);
  per-tenant in-memory snapshot refreshed every 60 s; failure keeps the last
  snapshot (stale); no redirects; key never logged.
- **Reconciler.** Only `ok` repositories. Match connection authority to
  `instance` (host plus non-default port; GitHub api → github.com), strip the
  connection's segment-aligned mount prefix from `namespace`; more than one
  matching connection → ambiguous, no row. Create missing rows bound to the
  project with `import_enabled=false`; link unlinked rows; never overwrite a
  different link (conflict); no connection → `connect_required`;
  remote-less projects listed, never reconciled.
- **Projects response and board.** Registry projects plus hand rows whose
  project is absent from the registry, filtered by
  `CardAccess.project_visible`; the dashboard's projects and slugs come from
  this endpoint, not from connections. Unbound tenants unchanged.
- **Picker and lock.** Project → Repository selects; preselect `/p/<slug>`
  else the tenant default; once `issue_ref` is set, PATCH may neither change
  `repository_id` nor clear/replace `issue_ref` (409 `target_locked`, under
  the row lock).
- **Status write-back.** Only REST card writes (a cockpit click) record an
  intent `issue_state_wanted` (`closed` entering `done`, `open` leaving it) in
  the same transaction; MCP and import writes never do. After commit the
  intent is applied through CFactory's provider layer (`git_providers.py`),
  audited, and cleared on success; while pending, the mirror neither
  overwrites status nor clears the sync error; `:sync` retries; already-
  matching state → clear without a call; unsupported provider → sync error.
- **Lost response.** `issue_create_started_at` set under the card row lock
  before `create_issue`; a retry adopts an issue carrying the card marker
  only after an exhaustive all-states search; otherwise it does not create
  and sets "possible duplicate" as the sync error; the original target is
  kept until resolved.
- **Legacy cards.** Backfill only where `repository_id` is NULL and the
  code-repository path match is unique; `project_id` set only where NULL;
  an admin-assigned project is never overwritten.
- **Import opt-out.** All-disabled repository sets poll nothing; Git
  Connections has the toggle.

## Steps

1. Re-vendor (manager), after Factory#4009 merges: copy
   `shared/factory-github/providers/` byte-exact into
   `apps/backend/runners/github/providers/`; bump the canonical pin in
   `.github/workflows/factory-github-drift.yml:37` to the merge commit.
   → verify by `diff -r` (no output) and the drift workflow's checker.
   Traps: never reformat vendored files.

2. Registry client (D1, B1).
   - `config.py`: `aifactory_registry: SecretStr` (env
     `CFACTORY_AIFACTORY_REGISTRY`, frozen, `repr=False`), parsed with
     `_parse_grants_bindings`; malformed → startup error; bindings require
     `CFACTORY_AIFACTORY_GRANTS_URL` (`_validate_grants_url`);
     `registry_binding(tenant)`.
   - `registry.py` (new): strict models (`extra=forbid`) with B1's types;
     `fetch_registry(settings, tenant, transport=None)` following
     `grants.py` (`follow_redirects=False`, 5 s, generic log line, org id
     check); snapshot store `{tenant: (fetched_at, projects, stale)}`;
     `registry_projects(tenant)` refreshes when older than 60 s.
   - `app.py:118-132`: one lifespan task refreshing every bound tenant every
     60 s, cancelled with the others when the app stops.
   → verify by `tests/test_registry.py` with a real-shaped snapshot (`ok`,
   `conflict`, `unresolved`, null slug/team/branch, a remote-less project):
   parses; extra field or wrong org id rejected; redirect not followed;
   failure keeps snapshot and marks stale; key absent from logs and
   `repr(settings)`; `PUT /api/services/aifactory` does not move requests.

3. Migration (B3, B5, B6, B10) after #575's head `c42a1e7b9d55`:
   - `git_repository.import_enabled` boolean not null, server default true.
   - `cards.issue_create_started_at` nullable datetime and
     `cards.issue_state_wanted` nullable string(8); `CardRow` only, not
     serialised (contract unchanged); both in `_LATE_COLUMNS`
     (`cards.py:640`).
   - Backfill per B3: cards with `repository_id IS NULL` and `issue_ref`
     set get `repository_id` from the unique same-tenant code repository
     whose `project` equals the ref's path; `project_id` is set only where
     NULL; if the card already has a different `project_id`, set
     `repository_id` only when that repository's `aifactory_project_id`
     equals it.
   - Single-head tests move: `tests/test_notes_publication_store.py:98`,
     `tests/test_investigation_store.py:123`.
   → verify by migration tests (unique match, ambiguous skipped, other
   tenant never matched, admin-assigned project preserved) and
   `tests/test_cards_api.py`.

4. Reconciler (D2, B1, B2, B10), new `reconcile.py`, after each successful
   refresh: `git_config.py` helper giving a connection's authority and mount
   prefix (GitHub `api.github.com` → `github.com`; GHE authority with port,
   `/api/v3` removed; GitLab authority with port, `/api/v4` removed, mount
   prefix kept); repository path = `namespace` minus the segment-aligned
   prefix; ambiguity → reported, no row; create/link/conflict per spec;
   `issue_import.py:749-756` polls only `import_enabled` rows and polls
   nothing when every row is disabled (no default fallback then);
   `routes_git_config.py` repository PATCH accepts `import_enabled` (org
   admin in grants mode, as other mutations).
   → verify by `tests/test_reconcile.py`: github.com; GHE with port and
   `/api/v3`; GitLab self-hosted with mount prefix in `namespace`; two
   connections on one host → ambiguous, no row; create (import off), link,
   conflict, `connect_required`, `conflict`/`unresolved` repositories
   skipped, archived keeps rows, second run no-op;
   `tests/test_issue_import.py`: disabled rows not polled, all-disabled
   polls nothing.

5. Projects response (D3, B8): `projects.py` and `routes_projects.py` merge
   registry projects (fields per spec, null slug → derived from name/id) with
   hand rows whose `aifactory_project_id` is absent from the registry
   (`registry: false`); `CardAccess.project_visible` filter; `resolve`
   resolves registry slugs.
   → verify by tests: bound tenant lists registry projects with
   repositories, `connect_required`, archived flag, remote-less project;
   unbound tenant unchanged (existing tests untouched); grants mode filters;
   stale snapshot still served.

6. Target lock, write-back, lost response (D4 server, D5, D6, B4-B7):
   - `card_ops.py` `update_card` (443-465): under the card row lock, with
     `issue_ref` set, a change to `repository_id` or a cleared/replaced
     `issue_ref` → 409 `target_locked` before any upstream call. A REST
     caller flag (from `routes_cards.py`, never from `mcp.py`) records
     `issue_state_wanted` when `status` enters or leaves `done`.
   - `git_providers.py`: `close_issue`/`reopen_issue` on its `IssueProvider`
     (111) and HTTP GitHub adapter (272), and wherever `build_provider`
     (979) builds GitLab, delegating to the re-vendored providers where it
     already does.
   - `github_sync.py`: `apply_state_wanted(card, ...)` after commit: fetch
     state, skip the call if it matches, else close/reopen; audit actor,
     card, issue, action; clear the intent on success; error →
     `github_sync_error`; the mirror path (256-272) leaves status and error
     alone while an intent is pending; `:sync` applies a pending intent.
   - Lost response (`github_sync.py:194`): set `issue_create_started_at`
     under the row lock; on retry search all states to exhaustion for the
     card marker (`_issue_body`) and adopt; if the provider's listing is
     capped or since-filtered (`git_providers.py:398-415`, GitLab one page),
     do not create, set "possible duplicate: check the issue tracker".
   → verify by `tests/test_status_writeback.py` and
   `tests/test_git_providers.py`: close/reopen through `build_provider` for
   GitHub and GitLab with recorded transports; REST done records and applies
   the intent with an audit entry; MCP move to done makes no upstream call;
   mirror does not overwrite while pending; matching state makes no write;
   failure keeps the intent and `:sync` retries; unsupported provider →
   error; target lock 409 for repository change and for clearing/replacing
   the ref, no upstream call; lost response adopts after exhaustive search
   and refuses when the listing is partial.

7. Frontend (D4, B8): `api.ts` write types gain `repository_id`; projects
   type gains the D3 fields; `useDashboard.ts:207-224` takes projects and
   slugs from the projects endpoint; `BacklogView.tsx` `CardForm` Project →
   Repository selects (create and edit), preselected from `projectRoute.ts`,
   read-only once `issue_ref` is set; `GitConnectionsPanel.tsx` registry
   project select when bound and the per-repository import toggle;
   regenerate `api-contract.json` (`scripts/dump_api_contract.py`);
   `openapi.yaml` for the new projects and PATCH fields.
   → verify by `npm test`, `tsc` and lint in `apps/frontend-web` with new
   cases (preselect from URL, locked after issue, payload carries
   `repository_id`, navigation lists a remote-less registry project, import
   toggle), and `dump_api_contract.py --check`.

8. Docs (manager): `docs/dev/environment-reference.md`
   (`CFACTORY_AIFACTORY_REGISTRY`; the grants URL also serves the registry),
   `docs/guides/token-gated-api.md` (registry key scope), import enablement
   for auto-added repositories, and that only cockpit status changes reach
   the issue. → verify by reading.

## Tests

Step checks, then the full backend suite (`PYTHONPATH=apps/backend pytest
-q`), the ratchets (`scripts/ratchet_lint.py`, ruff and mypy), the
planning-card conformance check, frontend tests/tsc/lint, and
`dump_api_contract.py --check`.

## Rollback

Unset `CFACTORY_AIFACTORY_REGISTRY` first (no reconciler; projects as
before; created rows keep `import_enabled=false`). For a code revert, an
admin deletes the reconciler-created rows (import disabled, bound to a
registry project) before the downgrade, because older code ignores the flag
and would poll them; then revert and downgrade.

## Plan review

Codex `gpt-6-luna` round 1 (2026-12-07): NOT READY, eight P1 and two P2,
all confirmed; folded in as spec amendments B1-B10 and the steps above.

Round 2 (2026-12-07): NOT READY, seven P1. Six are folded in as spec
amendments B11-B15 (grants on repository reads, intent revisions, pinned and
uniquely marked creates, late-column guards, provenance for rollback); the
steps above are to be read with them and are rewritten before approval. The
seventh (whether a REST status change is a sufficient human click for an
upstream close/reopen, AGENTS.md human-in-the-loop) is an owner decision.
Review cap reached.

## Deviations

None yet.

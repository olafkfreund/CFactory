---
status: approved
issue: 574
intent: intent/2026-11-23-574-cards-target-projects.md
---

# Spec: cards target registry projects; status reaches the issue

Paths are under `apps/backend/cfactory/` (backend) and `apps/frontend/src/`
(frontend) unless stated, read on the #575 branch (`feat/575-project-team-authz`,
PR #624), which this builds on. AIFactory facts are from `origin/dev` after
#2194 (AIFactory#2305).

## Design

### D1. Registry read (backend, new `registry.py`)

- Config: `CFACTORY_AIFACTORY_REGISTRY` — secret, environment only,
  `tenant=org_id:key` entries (same parser and rules as
  `CFACTORY_AIFACTORY_GRANTS`, `config.py` `_parse_grants_bindings`); each key
  is an AIFactory service key with `registry:read` for that org. Requests go
  only to the deployment-only `CFACTORY_AIFACTORY_GRANTS_URL` (renamed in docs
  to "AIFactory service-read URL"; the variable name stays), never to the
  Services-editable `aifactory_api_url`, no redirects.
- `GET {url}/api/orgs/{org_id}/registry` (AIFactory
  `routes/organizations.py:1007-1092`): full snapshot `{org_id, projects:
  [{id, slug, name, team_id, archived, repositories: [{id, provider, instance,
  namespace, default_branch, role, primary, status}]}]}`; no paging or ETag.
  Called with `include_archived=true` so archived projects are known.
- A per-tenant in-memory snapshot, refreshed every 60 s by one background task
  started in the app lifespan beside issue import (`app.py:118-132`), and on
  demand when older than 60 s. Strict response model; any failure keeps the
  last good snapshot, marks it stale, and logs without the key. No snapshot
  yet → registry features are absent (empty list), never an error for cards.
  shortcut: in-memory per process; a shared table if replicas disagree visibly.

### D2. Reconciler: registry repositories become `git_repository` rows

On each successful refresh, for each non-archived project and each repository
with `status` active:

- Match a tenant git connection by provider and **web host**: GitHub
  `api.github.com` → `github.com`; GHE and GitLab `base_url` authority with
  explicit port, the API suffix (`/api/v3`, `/api/v4`) removed and any mount
  prefix kept; compared case-insensitively with `instance` (AIFactory builds
  identities as `https://{instance}/{namespace}`, `project_store.py:414`).
- Match found, no row for `(connection_id, namespace)` → create the row with
  `aifactory_project_id = project.id`, not default, `import_enabled = false`.
- Row exists with no `aifactory_project_id` → set it. Row exists with a
  different one → leave it, report a conflict in the projects response.
- No matching connection → no row; the project is listed with
  `connect_required: true`.
- Never deletes or edits other fields. Archived, renamed or moved projects
  keep their rows and cards; renamed slugs follow the registry.
  Amended by `spec/2026-12-19-642-registry-unlink-departed-repos.md`: a registry-made
  row of a still-active project that stops listing it is unlinked.
- New column `git_repository.import_enabled` (default true for existing rows,
  false for reconciler-created rows); issue import (`issue_import.py:749-776`)
  polls only enabled rows, so auto-added repos cause no import storm. Admins
  enable import per repository in Git Connections.

### D3. Projects list and picker data

`GET /api/tenants/{t}/projects` (`routes_projects.py`, `projects.py:21-145`)
returns, for a tenant with a registry binding, the registry projects (id,
slug, name, archived, `connect_required`, `repositories: [{repository_id,
path, provider, primary}]` from matching rows) plus any hand-registered rows
whose `aifactory_project_id` is not in the registry (shown as today, marked
`registry: false`). Without a binding the response is as today. #575's
`CardAccess.project_visible` filters it. Archived projects are listed with
`archived: true`; the picker hides them, boards keep their cards.

### D4. Picker and target lock

- Frontend: the new-card and edit forms (`BacklogView.tsx` `CardForm`) get
  Project → Repository selects from D3; preselect the `/p/<slug>` project
  (`projectRoute.ts`), else the tenant default repository; send
  `repository_id`. Edit shows the selects only while the card has no
  `issue_ref`; otherwise the target is read-only text. `api.ts` write types
  gain `repository_id`; the card type gains `project_id`.
- Server-side lock: PATCH changing `repository_id` on a card with an
  `issue_ref` → `409 {"detail": "target_locked"}` (before #575's role
  checks run upstream calls; tenant and grants mode alike).
- Git Connections "add repository" (`GitConnectionsPanel.tsx`) replaces the
  free-text AIFactory id with a select of registry projects when the tenant
  has a binding (free text stays otherwise).

### D5. Status write-back (closes and reopens only)

- When a user write (REST PATCH/move, MCP update/move) changes a card with an
  `issue_ref` into `done`, CFactory closes the issue; out of `done`, it
  reopens it. Nothing else is pushed; the issue → card mirror stays as is.
- The mirror's own status updates (`github_sync.py` mirror path) never
  trigger write-back, so there is no loop. If the provider state already
  matches, no call is made.
- Runs after the card write commits; failure sets `github_sync_error` and is
  retried by the explicit `:sync` action; the card status is not rolled back.
- Provider: `reopen_issue` is added to the shared `IssueProvider` protocol
  with GitHub and GitLab implementations in Factory
  (`shared/factory-github/providers/`), then re-vendored byte-exact into
  `apps/backend/runners/github/providers/` (drift gate
  `factory-github-drift.yml`). Azure DevOps raises `NotImplementedError`,
  surfaced as a sync error.

### D6. Lost-response safety for issue create

Before calling `create_issue`, CFactory stores `issue_create_started_at` on
the card. If the call fails or the response is lost, the next attempt first
`fetch_issues` in the target repository created since that time and adopts an
issue whose body carries the card's trace marker (`github_sync.py:151-157`);
only if none is found does it create. The timestamp clears once a ref is
stored.

### D7. Legacy cards

A migration sets `repository_id` (and #575's `project_id`) for cards with no
`repository_id` whose `issue_ref` path matches exactly one tenant repository
row; others keep the default-repository fallback.

### Amendments after the plan review (2026-12-07)

The Codex plan review found eight P1 and two P2 gaps, all confirmed. These
rules replace the text above where they differ.

- **B1. Real registry shape.** Repository `status` is `ok`, `conflict` or
  `unresolved` (AIFactory `project_store.py:542`), not `active`; only `ok`
  rows are reconciled. `slug`, `team_id` and `default_branch` may be null.
  The returned `org_id` must equal the bound org, or the snapshot is
  rejected. Remote-less projects (no repositories) are listed, never
  reconciled.
- **B2. Host matching.** `instance` is host plus non-default port; a GitLab
  mount prefix is part of `namespace` (AIFactory `repo_ref.py:57-60,109-113`).
  Match the connection's authority to `instance`, then strip the
  connection's segment-aligned mount prefix from `namespace` to get the
  repository path. More than one matching connection → no row, reported as
  ambiguous; credentials are never chosen by host alone.
- **B3. Backfill keeps assignments.** D7 sets `project_id` only where it is
  NULL; a card with an admin-assigned project keeps it (its `repository_id`
  is still set only if the matched repository belongs to that project).
  Matches are taken from the code-repository path only; ambiguous matches
  are skipped.
- **B4. CFactory's own provider layer.** `git_providers.py` has its own
  `IssueProvider` protocol (111) and HTTP GitHub adapter (272) built by
  `build_provider` (979); close/reopen are added there (GitHub HTTP and the
  GitLab path it builds), using the re-vendored providers where it already
  delegates to them.
- **B5. Write-back is a persisted, human-gated intent.** Only a REST card
  write (a cockpit click) records a write-back intent
  (`cards.issue_state_wanted`: `closed`/`open`) in the same transaction as
  the status change; MCP and import writes never do (AGENTS.md
  human-in-the-loop rule). The write-back runs after commit, is audited
  (actor, card, issue, action), and clears the intent on success. While an
  intent is pending, the mirror does not overwrite the card's status or
  clear its sync error; `:sync` retries the intent.
- **B6. Lost response fails closed.** Adoption searches all issue states to
  exhaustion (every page) for the card marker; if the provider cannot list
  exhaustively (a capped or since-filtered listing), the retry does not
  create and leaves `github_sync_error` "possible duplicate: check the
  issue tracker". Create attempts per card are serialised (row lock) and
  keep their original target until resolved.
- **B7. Lock covers the issue reference.** Once a card has `issue_ref`,
  ordinary PATCH may neither change `repository_id` nor clear or replace
  `issue_ref` (409 `target_locked`), checked under the card's row lock.
- **B8. Board uses the authorized catalog.** The dashboard's project list
  and slugs (`useDashboard.ts:207-224`) come from the projects endpoint
  (D3), not from connections; hand rows with an `aifactory_project_id`
  absent from the registry stay listed.
- **B9. Pins and tests.** The re-vendor bumps `factory-github-drift.yml`'s
  canonical pin and the planning-card pin moves with #575; both single-head
  migration tests move.
- **B10. Import opt-out.** An all-disabled repository set polls nothing (no
  fallback to the default); the Git Connections repository row gets the
  import toggle; rollback disables reconciler-created rows' polling before
  downgrading (old code ignores the flag).

### Amendments after review round 2 (2026-12-07)

- **B11. Repository reads obey grants.** In grants mode,
  `git_config_ops.list_git_connections` and `list_git_repositories` (REST
  and MCP) return only repositories whose project the caller may see (org
  admins: all). This takes the git-config read part of CFactory#623.
- **B12. Intents carry a revision.** `issue_state_wanted` is paired with
  `issue_state_rev` (incremented per intent). Delivery is serialised per card
  (row lock held while choosing the intent, released for the provider call,
  re-taken to clear); a delivery clears the intent only if the revision is
  unchanged, so a late close cannot erase a newer reopen.
- **B13. Create is pinned and uniquely marked.** Before any network I/O the
  card stores `issue_create_attempt` (a random id), the resolved target
  (connection id and repository path) and the start time, under the row
  lock. The issue body carries the attempt id. A retry uses the stored
  target only, adopts only an issue with that exact attempt id (exactly one
  match), and while an attempt is unresolved the card's target is locked as
  if it had an `issue_ref`.
- **B14. Old schemas boot.** `import_enabled` is added to
  `_LATE_REPOSITORY_COLUMNS` (default true) and the new card columns to
  `_LATE_COLUMNS`, with a boot test against a pre-migration schema.
- **B15. Provenance for rollback.** `git_repository.source` (`manual` |
  `registry`, default `manual`) marks reconciler-created rows. Rollback
  disables polling for `source=registry` rows and deletes only those with no
  cards; referenced rows stay.

### Owner decisions after review round 2 (2026-12-07)

- **B16. Write-back needs its own confirmation.** A status change only
  records the intent (B5, B12); nothing is written upstream. The issue is
  closed or reopened only by a dedicated action,
  `POST /api/cards/{key}/actions/issue-state` (write scope, member on the
  card's project in grants mode, attributed through `identity_dep`, recorded
  in the HITL audit trail like `/api/actions/execute`). The cockpit shows a
  "Close issue on <provider>?" / "Reopen issue?" confirm button on cards with
  a pending intent. MCP does not expose the action. This replaces B5's
  "after commit" delivery; B12's revision rules apply to the action.
- **B17. Two pull requests.** PR A: D1-D4, D7, B1-B3, B7-B11, B14-B15
  (registry, reconciler, projects and board, picker, target lock, grants on
  repository reads). PR B: D5, D6, B4-B6, B12, B13, B16 (provider
  close/reopen, intents and the confirm action, lost-response-safe create).

## Alternatives rejected

- **A local registry table synced from AIFactory**: an in-memory snapshot is
  enough for a list refreshed every minute; rows that matter (repositories)
  are persisted by D2.
- **Pushing title/description edits**: owner decision 2026-11-23, status only.
- **Using `aifactory_api_url` for the registry**: a write key can change it
  (#575 deviation).
- **Auto-enabling import on new repositories**: import storms.

## Risks

- Host matching misses an exotic GitLab mount → project shows
  `connect_required`; no wrong binding. Tests cover GHE port and GitLab
  prefix.
- Factory provider change lands first; CFactory re-vendors in the same PR
  only after Factory merges (drift gate).
- AIFactory down → stale list, cards unaffected.

## Verification

Backend: registry client (strict model, failure keeps snapshot, no redirect,
key never logged), reconciler (create, link, conflict, connect_required,
archived, import disabled for new rows), projects response with and without
binding and under grants mode, target lock 409, write-back close/reopen on
user writes only (mirror updates make no call), lost-response adoption,
legacy migration; Factory provider tests for `reopen_issue` on GitHub and
GitLab; frontend tests for the picker (preselect from URL, locked after
issue). Full backend suite, frontend tests and lint, API contract check.

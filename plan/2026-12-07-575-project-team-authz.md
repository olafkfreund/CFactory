---
status: draft
issue: 575
spec: spec/2026-12-07-575-project-team-authz.md
coders:
  1: codex # owner: cheapest capable coder (gpt-6.2-sol); one Codex session runs steps 1-4 in order to keep its cache warm
  2: codex # same session
  3: codex # same session
  4: codex # same session
tiers:
  1: "heavy — migration with data backfill"
  2: "standard — pass a known value through creation paths, with tests"
  3: "heavy — security: identity, secrets and fail-closed grants client"
  4: "heavy — security: enforcement on every card route"
  5: "light — documentation (manager-executed)"
reviewers:
  - codex (plan) # agent-team default plan reviewer
  - claude (diff) # steps 1-4 are implemented by Codex
files:
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/issue_import.py
  - apps/backend/cfactory/mcp.py # create passes project_id only
  - apps/backend/cfactory/access.py
  - apps/backend/cfactory/grants.py
  - apps/backend/cfactory/enterprise.py
  - apps/backend/cfactory/auth.py
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/routes_cards.py
  - apps/backend/cfactory/routes_investigations.py
  - apps/backend/cfactory/routes_projects.py
  - apps/backend/cfactory/projects.py
  - apps/backend/migrations/versions/*_card_project_id.py
  - tests/test_card_access.py
  - tests/test_cards_api.py
  - tests/test_notes_publication_store.py
  - tests/test_investigation_store.py
  - tests/test_issue_import.py
  - docs/dev/environment-reference.md
  - docs/guides/token-gated-api.md
  - plan/2026-12-07-575-project-team-authz.md
dependencies: []
---

# Plan: project and team authorization inside a CFactory tenant

Approved decisions carried from the spec: cards get a nullable AIFactory
`project_id` (backfilled from the git repository, set on create/import,
changeable by org admins); `CardAccess` is tenant mode (no IdP, local, or a
key-only caller) or grants mode (a person with a verified OIDC email in a
tenant that has a grants binding); a `cockpit`-scoped key without a verified
token gets 401 when an IdP is configured; grants come from AIFactory
`POST /api/orgs/{org_id}/grants` (AIFactory#2315) per `(tenant, email)`,
cached 60 s, fail closed with 503; reads need viewer, writes member,
delete/assign admin; invisible = the identical 404; NULL-project cards are
org-admin only; work items, live pushes, progress, copilot and live agents
are out of scope (follow-up issue). Paths under `apps/backend/cfactory/`;
lines read at `f1c3ab6`. Depends on AIFactory#2315 being merged for the
live path; tests fake the endpoint.

## Steps

1. Card `project_id` and backfill.
   - `cards.py:172-262,344-394,695-753`: `project_id` on `CardRow` and
     `Card`, serialised in the card dict; SQLite compatibility as the other
     nullable columns (`db.py:116-151` pattern).
   - New migration in `apps/backend/migrations/versions/`, down_revision
     `a61fbc2d849e`: add the column and an index on
     `(tenant_id, project_id)`; backfill with one `UPDATE cards SET
     project_id = (SELECT r.aifactory_project_id FROM git_repository r
     WHERE r.id = cards.repository_id AND r.tenant_id = cards.tenant_id)
     WHERE project_id IS NULL`. Downgrade drops both.
   - Single-head tests: `tests/test_notes_publication_store.py:98` and
     `tests/test_investigation_store.py:103` move to the new revision.
   → verify by `pytest tests/test_notes_publication_store.py
   tests/test_investigation_store.py tests/test_cards_api.py -q` plus a new
   migration case (card with a repository that has a project gets it; one
   without stays NULL; another tenant's repository never matches).
   Traps: check the real table and column names of `git_repository` and
   `cards.repository_id` before writing SQL.

2. Creation paths.
   - `CardStore.create` (`cards.py:400-442`) and `card_ops.create_card`
     take `project_id`; REST create (`routes_cards.py:133-150`), MCP create
     (`mcp.py:1414-1417`) and `issue_import` (`257-285,476-477,549`) pass
     the resolved repository's `aifactory_project_id` (`git_connections`).
     `card_intake` keeps reading it from the git target (no change unless a
     card is created there).
   → verify by `pytest tests/test_cards_api.py tests/test_issue_import.py -q`
   with new cases: created and imported cards carry the project.
   Traps: MCP stays key-only (tenant mode); only creation changes.

3. Identity, grants client and access dependency.
   - `enterprise.py`: `oidc_email(token, settings) -> str | None`, reusing
     the verification of `oidc_actor` (`enterprise.py:103-201`), returning
     only a verified `email` claim.
   - `auth.py`: accept the scope name `cockpit` in key parsing
     (`auth.py:83-118`); expose `KeyStore.scopes_for`.
   - `config.py`: `aifactory_grants: str = ""` (env
     `CFACTORY_AIFACTORY_GRANTS`), parser `grants_binding(tenant) ->
     (org_id, key) | None` modelled on `extra_org_bindings_for` (524-541).
   - `grants.py`: `fetch_grants(settings, tenant, email)` with the HTTP
     adapter (`adapters/base.py:154-175`), 5 s timeout, 60 s TTL bounded
     LRU (1024), `GrantsUnavailable` on any failure (not cached); the key is
     never logged.
   - `access.py`: `CardAccess` (mode, roles, org_admin, `can(card,
     min_role)`, `project_visible(project_id)`), `card_access_dep`
     implementing spec D2, raising 401 for a cockpit key without a token
     when an IdP is configured and 503 on `GrantsUnavailable`.
   → verify by `pytest tests/test_card_access.py tests/test_enterprise.py -q`
   (new file: each mode, role ladder, NULL project, cockpit 401, 503 and no
   caching of failures, cache hit within 60 s; signed tokens with the
   stubbed JWKS of `tests/test_enterprise.py:190-213`; the AIFactory call
   faked with the transport used in `tests/test_card_intake.py:52-63`).
   Traps: `identity_dep` stays the audit seam; do not change its output.

4. Enforcement on every card route.
   - `card_ops.py`: `visible_card(store, key, access, min_role)` returning
     the card or raising the same not-found `get_card` (`card_ops.py:296`)
     raises; `list_cards` (207) filters by `access.can(card, "viewer")`
     before counting.
   - `routes_cards.py` (113-468), `routes_investigations.py` (74-204, card
     routes only) and `routes_projects.py:18-34` (filter derived projects
     with `access.project_visible`) take `card_access_dep` and apply the
     spec D4 roles. `PATCH` accepts `project_id` for org admins only (403
     otherwise).
   - `tests/test_card_access.py`: a route sweep over every mounted
     `/api/cards*`, `/api/investigations/cards*`, `/api/cards/*/investigate*`
     and `/api/tenants/*/projects*` route with a person holding no grants:
     only 404, 403 or empty results; plus per-role cases.
   → verify by `pytest tests/ -q -k "card or tenant or investigation or
   project or enterprise or auth"` and then the whole backend suite.
   Traps: count after filtering; keep the 404 body identical to today's.

5. Docs (manager). `docs/dev/environment-reference.md`:
   `CFACTORY_AIFACTORY_GRANTS` (format, secret, enforcement per bound
   tenant, 503 when AIFactory is down); `docs/guides/token-gated-api.md`:
   the `cockpit` scope for the browser key and that key-only callers stay
   tenant-wide. → verify by reading.

## Tests

Step commands above, then the full backend suite (`pytest tests -q`) and
the repo's lint/type checks as CI runs them.

## Rollback

Revert the commits and downgrade the migration (drops `project_id`). Unset
`CFACTORY_AIFACTORY_GRANTS` to return every tenant to tenant mode without a
redeploy of code.

## Deviations

None yet.

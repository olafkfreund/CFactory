---
status: approved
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
  - apps/backend/cfactory/routes_connect.py # A2
  - apps/backend/cfactory/routes_git_config.py # Step 4 deviation
  - apps/backend/cfactory/routes_services.py # Step 4 deviation
  - apps/backend/cfactory/investigations.py # A6, A7
  - apps/backend/cfactory/routes_investigations.py
  - tests/test_connect_vscode.py # A2
  - tests/test_investigation*.py # A6, A7: existing investigation tests that need the project
  - tests/test_card_intake.py # A3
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
   - A6: `CardStore.create_investigation_card` (`cards.py:998-1024`)
     stores the binding's project; test a member creating an
     investigation card and then reading it.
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
   - A1: with an issuer and bindings configured but no key carrying
     `cockpit`, settings validation raises at startup; test the cockpit key
     without a token: 401 with an issuer, unchanged without one.
   - A5: `aifactory_grants` is `SecretStr` (or `Field(repr=False)`); a
     sentinel test checks `repr(settings)`, log output on a failed fetch and
     the exception text never contain the key; malformed bindings raise;
     responses with wrong types (for example `org_admin: "false"`) give 503
     and are not cached.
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
   - A2: `routes_connect.py` token and vscode handoff return 403 for a
     `cockpit` key when an issuer is configured; `mcp.py` refuses `cockpit`
     keys then, checked before both authentication success paths
     (including the legacy MCP secret branch at `mcp.py:1262-1274`), with a
     test where the cockpit key also equals a legacy MCP secret. Tests for both endpoints and MCP with a cockpit key and a
     separate service key.
   - A3: PATCH of `repository_id`/`issue_ref` checks member on the
     destination project (admin for project-less) and updates
     `project_id`; dispatch (`card_intake.py:887-908`) checks the resolved
     target's project equals the card's and the caller holds member;
     refusal is 403 with no upstream request (assert the fake transport saw
     none). The same check runs on the implicit path: create or promote of
     a ready card reaches `dispatch_card` through `card_ops.py:143` and
     `card_intake.py:814-838`, and Git sync runs before intake at
     `card_ops.py:379`; check before any of them contacts upstream, and test
     promotion as well as explicit dispatch.
   - A3b: the repository actually contacted must be the authorized one:
     Git sync fetches from `issue_ref.project` (`github_sync.py:202-204`)
     and import honours an explicit `project` (`issue_import.py:483-487`),
     while resolution prefers `repository_id` (`cards.py:1813-1825`). Refuse
     (422) a card or import whose `issue_ref` project differs from the
     authorized repository before fetching; test mismatched inputs on sync
     and import.
   - A4: `issue_import.py:306` and `351-355` skip cards the caller may not
     change and do not count them; test an admin-reassigned card. A
     restricted (grants-mode) import never advances the shared repository
     watermark (`issue_import.py:565-581`): only unrestricted passes do,
     and its counts are computed from visible cards; test a restricted
     import followed by an incremental poll that still sees the skipped
     update.
   - A7: the sweep enables investigations, covers all card operations,
     investigation create/dispatch/recover/run/logs/lease/stop and both
     project routes, and compares status and body of an invisible card
     with the same route's missing-card answer for the same key, in two
     isolated fixtures (missing vs present-but-invisible), because
     `routes_cards.py:53-54` puts the key in the body; 403 only for visible
     but insufficient role. Investigation dispatch answers a missing card
     with 409 (`investigations.py:324-331`); in grants mode an invisible
     card gets the same 409 there, so the sweep compares against the
     route's own missing-card answer, not a fixed 404.
   Traps: count after filtering; keep the 404 body identical to today's.

5. Docs (manager). `docs/dev/environment-reference.md`:
   `CFACTORY_AIFACTORY_GRANTS` (format, secret, enforcement per bound
   tenant, 503 when AIFactory is down); `docs/guides/token-gated-api.md`:
   the `cockpit` scope for the browser key and that key-only callers stay
   tenant-wide. → verify by reading.

## Plan review

Codex `gpt-6-luna` round 1 (2026-12-07): NOT READY, seven P1, all
confirmed and folded in as spec amendments A1-A7 and the step additions
above.

Codex `gpt-6-luna` round 2: NOT READY, three P1 (implicit dispatch path,
issue repository actually contacted, legacy MCP secret branch) and two P2
(shared import watermark, sweep baseline), all confirmed and folded into
steps 4 (A2, A3, A3b, A4, A7). Review cap reached; the diff review is the
backstop.

## Tests

Step commands above, then the full backend suite (`pytest tests -q`) and
the repo's lint/type checks as CI runs them.

## Rollback

Revert the commits and downgrade the migration (drops `project_id`). Unset
`CFACTORY_AIFACTORY_GRANTS` to return every tenant to tenant mode without a
redeploy of code.

## Deviations

Step 2: the A6 member create-then-read test moves to step 4, where roles exist; step 2 checks that investigation cards store and return the binding's project_id.

Step 3: grants use a deployment-only CFACTORY_AIFACTORY_GRANTS_URL, not aifactory_api_url, because a write key can change the latter through PUT /api/services/aifactory (routes_services.py:114) and would receive the grants key.

Step 4: Git configuration and service endpoint mutations require org admin in grants mode, because A3/A3b depend on repository bindings a write key could otherwise change (routes_git_config.py:644, routes_services.py:114).
- After the diff review (manager): a repository in a project the person
  cannot see answers investigation create like an unknown repository
  (404 `no_repository`, review P3-2); `project_id` on PATCH needs org admin
  only in grants mode, so tenant-wide callers keep assigning projects as
  before (review P3-3). Git-config reads still list every repository
  (review P3-1): moved to the follow-up issue with the D5 surfaces.
- CI on PR #624 (manager): the route sweep and git-config tests read the
  route list from the OpenAPI document, because FastAPI 0.16x (CI) includes
  routers lazily and `app.routes` no longer lists them; a typed partial card
  in `card_ops.create_card` for the mypy ratchet; no side effects inside
  asserts (CodeQL). `card.project_id` lands in the hub contract first
  (Factory#4008), then `planning-card-conformance.yml`'s `HUB_PIN_SHA` moves
  to that commit.

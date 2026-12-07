---
status: approved
issue: 575
intent: intent/2026-12-07-575-project-team-authz.md
---

# Spec: project and team authorization inside a CFactory tenant

Paths are under `apps/backend/cfactory/` unless stated, read on `origin/dev`
at `f1c3ab6`. Owner decisions (intent): grants come from AIFactory
(AIFactory#2315, `POST /api/orgs/{org_id}/grants`), key-only callers stay
tenant-wide, cards without a project are for org admins only.

## Design

### D1. Card project

- `CardRow`/`Card` (`cards.py:172-262,344-394`) gain nullable
  `project_id String(128)` (an AIFactory project id), indexed with
  `tenant_id`. Alembic migration after head `a61fbc2d849e`; it backfills
  `project_id` from `git_repository.aifactory_project_id`
  (`git_connections.py:140-155`) through the card's `repository_id`, in the
  same tenant. The single-head tests (`tests/test_notes_publication_store.py:98`,
  `tests/test_investigation_store.py:103`) move to the new head.
- Creation sets it: `card_ops.create_card` → `CardStore.create`
  (`cards.py:400-442`) takes `project_id`; REST/MCP create and
  `issue_import` (`issue_import.py:257-285,476-477`) pass the resolved git
  repository's `aifactory_project_id`; a card without a repository keeps
  NULL.
- An org admin may set or change it with `PATCH /api/cards/{key}`
  (`project_id` field); anyone else sending it gets 403.

### D2. Who is asking (`access.py`, new)

`card_access_dep` returns a `CardAccess`:

- `mode="tenant"`: every card of the tenant, as today. Used when no IdP is
  configured (`CFACTORY_OIDC_ISSUER` unset), for local single-user mode,
  and for key-only callers (owner decision 2), **except** a key that carries
  the new `cockpit` scope (`auth.py` scopes; the key nginx injects for the
  browser, `charts/cfactory/templates/frontend-deployment.yaml:56-63`):
  with an IdP configured, a cockpit-key request without a verified ID token
  gets 401, so dropping the token never widens access.
- `mode="grants"`: a verified person (`enterprise.oidc_actor` path, new
  helper `oidc_email` returning the verified `email` claim only; no email →
  no grants). Their grants come from D3 for the request's tenant.
- Enforcement is per tenant: a tenant with no grants binding (D3) stays in
  `mode="tenant"` for persons too, with one startup warning per tenant.
  CFactory#574 must only list registry projects for bound tenants.

`CardAccess.can(card, min_role)`: tenant mode → True; grants mode → the
card's `project_id` has a role at or above `min_role` (viewer < member <
admin), or `project_id` is NULL and the person is an org admin; org admins
also pass for every project of their org.

### D3. Grants client (`grants.py`, new)

- Config (`config.py`): `aifactory_grants` — entries `tenant=org_id:key`
  (or `org_id:key` for the default tenant), parsed like
  `extra_org_bindings_for` (`config.py:524-541`). The key is a
  `grants:read` AIFactory service key; it is a secret, read from env only,
  never logged.
- `fetch_grants(tenant, email)` POSTs `{"email"}` to
  `{aifactory_api_url}/api/orgs/{org_id}/grants` with the bearer key through
  the existing HTTP adapter (`adapters/base.py:154-175`), timeout 5 s.
  Result `{org_admin, roles: {project_id: role}}`, cached per
  `(tenant, email)` for 60 s in memory (bounded LRU, 1024 entries).
- AIFactory unreachable, non-200 or malformed → the person's request gets
  `503 {"detail": "Authorization service unavailable"}`; never falls back
  to tenant mode (fail closed). Failures are not cached.

### D4. Enforcement

Every route below gets `CardAccess`. Reads need viewer, changes member,
delete and project assignment admin. A card the caller may not see gives the
identical `404` an unknown card gives today, for reads and writes alike.

- `routes_cards.py`: list and its counts (113, filter before counting),
  sync-state (211), get (235), comments (247), stage run (448); create (133:
  member on the target project; a NULL project needs org admin), import
  (162: same rule per created card), sync-github, actions
  plan/code/test/run/stop, patch, delete (270-468).
- `routes_investigations.py`: the per-card routes (115-204) and card create
  (74, as create above). `/api/investigations/context` (32-55) is
  tenant-level metadata and unchanged.
- `routes_projects.py:18-34`: list and resolve return only projects the
  person holds a role on (all for an org admin).
- MCP (`mcp.py`) is key-only and therefore tenant mode: unchanged.

### D5. Out of scope (follow-up issue)

Work items, live pushes, progress, rollups, copilot and live agents
(`routes_workitems.py`, `routes_events.py`, `ws.py`, `progress.py`,
`routes_copilot.py`, `routes_live_agents.py`) carry no project and stay
tenant-wide. CFactory#574 does not widen them. This narrows the intent's
outcome line for "work-item views"; a follow-up issue maps work items to
their card's project.

### Amendments after the plan review (2026-12-07)

The Codex plan review found seven P1 gaps, all confirmed. These rules
replace the text above where they differ.

- **A1. Cockpit key is required, not optional.** A tenant enters grants
  mode only when an IdP is configured, the tenant has a grants binding, and
  at least one configured key carries the `cockpit` scope; with bindings
  and an issuer but no cockpit key, startup fails with a clear error. The
  browser key must be the cockpit key (`docs/guides/token-gated-api.md`).
- **A2. No credential handoff to people.** With an IdP configured,
  `GET /api/connect/token` and `/connect/vscode` (`routes_connect.py:31,66`)
  return 403 to every caller presenting a `cockpit` key; editor users get
  their own keys out of band. MCP (`mcp.py:1282-1291`) refuses `cockpit`
  keys when an issuer is configured, so the browser key never acts as a
  key-only caller.
- **A3. Retargeting and dispatch follow the destination.** Changing a
  card's `repository_id` or `issue_ref` (`cards.py:469-472`) needs member
  on the destination repository's project (admin for a project-less
  destination), and sets the card's `project_id` to it. Dispatch
  (`card_intake.py:887-908`) checks that the resolved target's project is
  the card's project and that the caller holds member on it; otherwise 403
  and no upstream request.
- **A4. Import respects existing cards.** Issue import updates an existing
  card (`issue_import.py:306`) and picks comment-refresh targets
  (`issue_import.py:351-355`) only for cards the caller may change; others
  are skipped and not counted.
- **A5. Grants key is a secret.** The setting is `SecretStr`/`repr=False`
  and never appears in `repr(settings)`, logs or tracebacks; a malformed
  binding is a startup error; a response whose types are not exactly
  `{org_admin: bool, projects: [{id: str, role: str}]}` is a failure (503,
  not cached).
- **A6. Investigation cards carry the project.**
  `CardStore.create_investigation_card` (`cards.py:998-1024`) stores the
  resolved binding's project.
- **A7. Not-found is compared per route.** The sweep enables
  investigations and compares status and body for an invisible card with
  the same route's answer for a missing one (cards: `routes_cards.py:53`;
  investigations: `investigation_not_found`, `investigations.py:435-438`).
  403 is only for a visible card the caller lacks the role for.

## Alternatives rejected

- **Trusting an `X-Auth-Request-Email` header**: forgeable on the
  direct-to-backend host (`enterprise.py:15-24`).
- **A CFactory-local grant table**: owner decision 1.
- **Falling back to tenant mode when AIFactory is down**: silently widens
  visibility.

## Risks

- **Route left out** → a card leaks. Mitigation: a sweep test over every
  `/api/cards*`, `/api/investigations*` and `/api/tenants/*/projects*`
  route with a person who has no grants: only 404 or empty lists.
- **Existing IdP deployments** upgrade into enforcement only once the
  tenant gets a grants binding; until then nothing changes (warned).
- **AIFactory outage** blocks people from the cockpit (503) while key users
  keep working. Accepted (fail closed).
- **Backfill** misses cards whose repository lost its project: they become
  admin-only. Accepted (decision 3).

## Verification

`pytest tests/test_card_access.py tests/test_cards_api.py
tests/test_tenant_scoping.py tests/test_multi_tenant.py tests/test_enterprise.py
tests/test_notes_publication_store.py tests/test_investigation_store.py -q`
with a faked AIFactory grants endpoint: viewer reads but cannot write,
member writes, admin deletes and assigns projects, no-grant person gets
404/empty everywhere, NULL-project cards admin-only, cockpit key without a
token gets 401 when an IdP is set, key-only callers unchanged, AIFactory
down gives 503 and nothing cached, single-user mode unchanged.

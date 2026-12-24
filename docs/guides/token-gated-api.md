# Connecting Editors & External Clients to CFactory

The `factory-vscode` extension (and any external client) talks to CFactory's API
with `Authorization: Bearer <token>`. This guide covers **how a user connects**
and **how an operator enables it** — in every deployment scenario, with or
without SSO.

---

## Quickstart — connect VS Code (users)

> For the hosted deployment at `cfactory.freundcloud.org.uk`.

1. **Get your token.** Open **<https://cfactory.freundcloud.org.uk/settings/token>**
   (log in if prompted) and copy the token with the **Copy** button. The page also
   shows the **API URL** to use.
2. **Configure the extension** (VS Code → Settings, or `settings.json`):
   ```jsonc
   "factory.cfactoryUrl": "https://cfactory-mcp.freundcloud.org.uk",
   "factory.cfactoryToken": "<paste the token>"
   ```
   Or run **Factory: Set CFactory Token** and paste it.
3. **Connect.** The status bar should go green and the pipeline view populates.

> ⚠️ **Use the API URL from the token page, not the cockpit URL.** The cockpit
> (`cfactory.freundcloud.org.uk`) is gated by browser SSO and will *reject* a
> pasted token. The API URL (`cfactory-mcp.freundcloud.org.uk`) goes straight to
> the backend, where your token is the gate.
>
> If you previously set `factory.keycloak.issuerUrl`, clear it — otherwise the
> extension tries SSO login first. With it blank, it uses your pasted token.

That's it. The token doesn't expire; it stays valid until an operator rotates it.

---

## How it works

```
Browser  ──▶ cloudflared ──▶ oauth2-proxy (SSO) ──▶ cockpit nginx ──▶ backend
            cfactory.…                                (injects key)    (keystore)

Editor   ──▶ cloudflared ─────────────────────────────────────────▶ backend
            cfactory-mcp.…   (no SSO proxy; your bearer token is the gate)  (keystore)
```

- The **browser cockpit** is protected by SSO (oauth2-proxy). Inside, the cockpit
  nginx injects the API key for you, so the UI keeps working.
- The **editor** uses a **direct-to-backend host** (here `cfactory-mcp…`, which
  also serves the read-only MCP endpoint) and presents the **token** itself;
  CFactory's keystore validates it.
- With **no keys configured** the API denies every request (Factory#312), unless
  `CFACTORY_API_DEV_OPEN=true` — the local-dev opt-in the nix dev shell sets. In
  that dev-open mode the editor connects with no token at all.

## Scenario coverage

| Deployment | Front-door auth | How the editor connects |
|---|---|---|
| **Local / dev** | none (open) | No token needed — the extension sends no `Authorization`; the open API accepts it. |
| **Self-hosted, no SSO** | CFactory API key | The Quickstart above — enable the keystore, paste the token from `/settings/token`. |
| **SSO (Keycloak/oauth2-proxy)** | proxy | Either the API key (Quickstart), **or** the optional OIDC layer below. |
| **Other proxy** (Authelia, basic-auth, mTLS) | proxy-specific | API key on a direct-to-backend host, or open + a network ACL. |

The **API key** is the universal path — it depends on nothing but CFactory.
Keycloak OIDC is an optional convenience that only applies under Keycloak.

---

## Operator runbook — enabling the API key (Path B)

What makes the Quickstart work. The danger is enforcing the keystore *before* the
cockpit nginx injects the key, which would 401 the UI — so do it in two stages.

### 0. Pick the editor host
The editor needs a hostname that reaches the backend **without** going through the
SSO proxy. On this deployment we reuse the existing `cfactory-mcp.freundcloud.org.uk`
cloudflared host (→ `cfactory:3111`); the keystore middleware leaves `/mcp` exempt,
so the MCP server and the editor API coexist. Any direct-to-backend host works.

### 1. Create the Secret
One key, two forms — the scoped string for the backend, the bare key for nginx:
```
KEY="cfk_$(python3 -c 'import secrets;print(secrets.token_hex(24))')"
kubectl -n factory create secret generic cfactory-api-keys \
  --from-literal=api-keys="${KEY}:read,write" \
  --from-literal=api-key="${KEY}"
```
(For a read-only editor token, use `:read` instead of `:read,write`.)

**With per-project authorization (CFactory#575).** When `CFACTORY_OIDC_ISSUER`
and `CFACTORY_AIFACTORY_GRANTS` are both set, the key nginx injects for the
browser must also carry the `cockpit` scope (`${KEY}:read,write,cockpit`),
and startup refuses to run without one. A request with that key but no
verified ID token gets `401`, so dropping the token never widens access. The
cockpit key is refused at `/api/connect/token`, `/connect/vscode` and `/mcp`;
give editor and MCP users their own keys without `cockpit`. Those key-only
callers stay tenant-wide, limited by their scopes.

#### Work items, live pushes and consoles (CFactory#636)

A work item belongs to project P only when every writer (poll, upstream feed or
event, per service task) reported a repository, every reported repository is
connected to a project, and all of them give the same P. Everything else has no
project and only org admins see it. Rows written before the reports were
recorded, events accepted without a factory key, and rows moved between tenants
stay admin-only for good. `repo_reports` is only ever added to.

Under grants, a caller who is not an org admin gets their projects' items only,
from: the work-item, search, needs-you, rollup, token, cost, anomaly, activity
and progress reads; `POST /api/copilot/ask`; `propose` and `execute` (execute
needs `member` on the item's project and must equal what `propose` would return
now); `/api/live-agents` and its console socket; and `/api/ws`. `/api/refresh`
gives them no counts, `/api/audit*` is org admin only, and `POST /api/events`
refuses a `cockpit` key. A hidden item answers like an unknown one. Tenants
without a grants binding, org admins and key-only callers are unaffected.

A browser socket is identified by `X-Forwarded-Id-Token` on the upgrade, closes
when the token expires, and a `cockpit`-key upgrade needs an `Origin` whose host
is the request's `Host` or is on the CORS allow list.

Grants are cached for at most 60 seconds, counted from when the read from
AIFactory began. No live push or console frame is sent on an older read: the
caller is judged again, and if that decision has also expired the push is
dropped or the console closes. A console also closes when the item lookup takes
longer than its 5 seconds twice in a row.

Before enabling grants mode, check:

- PFactory#1224, TFactory#1828 and AIFactory#2364 are done; until factories
  report repositories, items map to no project and members see none of them.
- The backend logs no `unauthenticated ... accepted in warn mode` for factory
  events: such an event leaves its item admin-only for good.
- Behind the auth proxy, the forwarded ID token is still unexpired on socket
  upgrades and REST calls, and the browser's `Origin` passes.

To roll back, turn grants mode off first. Keep the `repo_reports` column, its
migration and its column guard. Before grants mode is turned on again after old
code (or mixed replicas) has written rows, run once in a backend pod, after every
replica runs the new code:

```
python -c "from cfactory.store import get_store; get_store().distrust_all('rollback')"
```

### 2. Stage 1 — inject, keystore still open
Give the **frontend** the bare key so nginx injects it. Helm:
`frontend.apiKey.enabled=true`. Raw manifest — add to the frontend container env:
```yaml
- { name: CFACTORY_API_KEY, valueFrom: { secretKeyRef: { name: cfactory-api-keys, key: api-key } } }
```
Roll out and confirm the cockpit is unaffected (injecting a key in open mode is a
no-op).

### 3. Stage 2 — enforce
Give the **backend** the keystore + the public API URL. Helm: `apiKeys.enabled=true`
and `config.publicApiUrl=https://cfactory-mcp.freundcloud.org.uk`. Raw manifest —
add to the backend container env:
```yaml
- { name: CFACTORY_API_KEYS, valueFrom: { secretKeyRef: { name: cfactory-api-keys, key: api-keys } } }
- { name: CFACTORY_PUBLIC_API_URL, value: "https://cfactory-mcp.freundcloud.org.uk" }
```
Roll out. The cockpit still works (nginx injects the key); `/settings/token` now
shows the token + URL.

### 4. Verify
```
# cockpit through nginx → 200    | editor host without key → 401, with key → 200
curl -so /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $KEY" \
  https://cfactory-mcp.freundcloud.org.uk/api/workitems   # 200
curl -so /dev/null -w '%{http_code}\n' \
  https://cfactory-mcp.freundcloud.org.uk/api/workitems   # 401
```

### What stays open
The keystore middleware enforces `/api/*` and `/connect/*` only. Exempt: `/health`
(k8s probes), `/mcp` (guarded by its own scope check — the legacy `CFACTORY_MCP_SECRET`
full-scope bearer or a scoped key from this same keystore; it denies when neither is
set). Write endpoints additionally require a `write`-scoped key.

`/api/events*` (the inbound webhook from the sibling factories) requires a
`write`-scoped key under `CFACTORY_EVENTS_AUTH_MODE` (CFactory#501). In `warn`
(the default) a call without one is still accepted, but logged as
`unauthenticated '/api/events' accepted in warn mode (would be 401); total=N`.
Warn mode accepts events even with no keys configured; only enforce applies the
#500 fail-closed rule. Set `enforce` once those lines stop appearing; any other
value also rejects.
The senders send `Authorization: Bearer $APP_API_TOKEN`, so that token must be
a `read,write` key in `CFACTORY_API_KEYS`.

### Rolling back
Set `apiKeys.enabled=false` (and `frontend.apiKey.enabled=false`), or remove the two
env vars. With no keys the API now DENIES every request (Factory#312); reopening
it needs `CFACTORY_API_DEV_OPEN=true` via `config.extraEnv`, which removes all
API auth — an emergency stopgap only, never a resting state. Rotating
the key = update the Secret and restart both deployments.

---

## Operator runbook — optional Keycloak OIDC layer (Path A)

Where the cockpit is fronted by oauth2-proxy + Keycloak, a user can skip the API
key and log in with the **same SSO**: the editor obtains a Keycloak access token
(`Factory: Login`) and sends it as the bearer. Needs **no CFactory changes** — only
that oauth2-proxy accept a JWT bearer.

1. **oauth2-proxy** (`oauth2-proxy-cfactory`): add
   `--skip-jwt-bearer-tokens=true` and `--oidc-extra-audience=<editor client id>`,
   so a valid Keycloak JWT bypasses the interactive login.
2. **Keycloak**: create a **public PKCE client** (e.g. `factory-vscode`) with the
   loopback redirect URIs the extension uses (`http://localhost/*`,
   `http://127.0.0.1/*`, `http://localhost:*/callback`) and an audience mapper
   adding the oauth2-proxy client id to the token `aud`.
3. **Editor settings**:
   ```jsonc
   "factory.cfactoryUrl": "https://cfactory.freundcloud.org.uk",
   "factory.keycloak.issuerUrl": "https://keycloak.freundcloud.org.uk/realms/factory",
   "factory.keycloak.clientId": "factory-vscode"
   ```
   then run **Factory: Login**. The token auto-refreshes; no key handling.

### A vs B
- **A** reuses SSO identity (auto-refresh, no key to manage) but only works under
  Keycloak and grants whatever the cockpit grants (no read/write scope split).
- **B** works anywhere and supports scoped read-only vs read-write keys.

They are not exclusive — the extension prefers OIDC and falls back to a stored
token, so both can be enabled at once.

---

## Operator runbook — naming the human in the audit trail

**The user story.** A compliance reader opens the cockpit's Audit view, sees
`approve_review`, and asks the only question an audit trail exists to answer:
*who approved this?* An API key cannot answer it — every cockpit user shares
one, so the honest answer is `unattributed:key-9986a9f1…`, "this client did".
Where the cockpit is behind oauth2-proxy the deployment already knows the
answer, and two settings make the trail say it.

### Options, and what each one does when unset

| Setting | Set | Unset |
|---|---|---|
| `CFACTORY_OIDC_ISSUER` (Helm `config.oidcIssuer`) | Actor becomes `user:<email>` — the person who confirmed the action | Actor stays `unattributed:key-<digest>` — honest, just not a person. **This is the default.** |
| `CFACTORY_OIDC_AUDIENCE` (Helm `config.oidcAudience`) | The token's `aud` must match this client id | Any token the issuer signed is accepted |

Nothing else changes: authorization is still the keystore's, the API key is
still what gates the request, and no schema migration is involved.

**Which entries this covers.** Both halves of a confirmed action: the card
mutation itself (`create_card`, `sync_card_github`, `import_cards`, …) *and* the
`read_git_credential` entry that action's provider call appends when it unseals
the tenant credential. The second one used to say `system` regardless of who
pressed the button (#334) — the actor was resolved at the route and then dropped
before the credential read. Background work (the event ingress advancing a
sequence, a poll) still says `system`, which is what it is.

### Enable it

```
helm upgrade ... --set config.oidcIssuer=https://keycloak.example/realms/factory
```

The cockpit nginx already forwards the ID token oauth2-proxy injects (as
`X-Forwarded-Id-Token`, because the `Authorization` header is overwritten with
the CFactory key on the way through). No oauth2-proxy change is needed —
`injectRequestHeaders` with `claim: id_token` is the stock configuration.

Verify: confirm any action in the cockpit, then

```
curl -s -H "Authorization: Bearer $KEY" .../api/audit \
  | jq -r '.entries[0].actor'      # -> user:you@example.com
```

### Why not just trust a header

The obvious cheaper move is `injectRequestHeaders: X-Auth-Request-Email` and
believing it. **Do not.** The backend is also reachable on the editor host
(`cfactory-mcp.…`), where a write-scoped API key is the only gate — so a
plaintext identity header there is typed by the caller, and any key holder could
sign someone else's name against an approval. The ID token is signed by the IdP
and verified here against its JWKS, so it does not matter which hop the request
arrived over. Anything that fails to verify falls back to the key reference; the
trail never invents a name.

Residual: a captured, still-valid ID token replayed on the editor host would
name its subject. `exp` bounds that window. Closing it means the backend is
reachable only through the proxy — perimeter work, tracked in Factory#312.

---

## Read-only investigations (`CFACTORY_INVESTIGATIONS`)

Read-only investigations (#561) dispatch bounded investigation runs to AIFactory
over REST (`/api/investigations/context`, `/api/investigations/cards`,
`/api/cards/{key}/actions/investigate`, `/api/cards/{key}/investigate`, and
`/api/cards/{key}/investigate/{run_id}[/logs|/lease|/stop]`) and MCP
(`cfactory_investigation_context`, `cfactory_create_investigation_card`,
`cfactory_investigate_card`, `cfactory_investigation_lease`,
`cfactory_investigation_stop`, `cfactory_investigation_get`,
`cfactory_investigation_logs`, `cfactory_investigation_recover`). The feature is
controlled by `CFACTORY_INVESTIGATIONS` (Helm `config.investigations`), which
defaults to `off` (`off` | `on` | `drain`).

- **Write key required, dev-open refused:** every investigation write (card
  creation, dispatch, lease, stop) requires the `write` scope backed by a
  configured key store (`CFACTORY_API_KEYS`, or `CFACTORY_MCP_SECRET` on MCP).
  Requests admitted only via `CFACTORY_API_DEV_OPEN=true` or
  `CFACTORY_MCP_DEV_OPEN=true` are refused with 403 `keys_required`. Reads
  require the `read` scope.
- **Single-tenant only:** when `CFACTORY_MULTI_TENANT=true`, every investigation
  route and MCP tool refuses with 409 `multi_tenant_unsupported`.
- **Rollback order (`on` -> `drain` -> `off`):**
  1. Switch `CFACTORY_INVESTIGATIONS` from `on` to `drain`. Card creation and
     dispatch immediately refuse with 503 `investigations_draining` and are
     hidden from MCP `tools/list`, while lease, stop, recovery and status/log
     reads continue to work.
  2. Wait until every investigation card with a recorded `run_id` reports
     `pods_gone: true` and AIFactory shows no live run for the investigated
     projects.
  3. Switch `CFACTORY_INVESTIGATIONS` to `off` to unmount the routes and hide
     all investigation tools.

---

## Reference

**Endpoints**
- `GET /settings/token` — the copy page (also `GET /api/settings/token` → `{token, configured, connect_url}`).
- `GET /connect/vscode?redirect=<editor cb>&state=<nonce>` — one-click hand-off; 302s to `<redirect>?token=…&state=…`.

**Settings** (`CFACTORY_*` env / Helm `config.*` + `apiKeys.*` + `frontend.apiKey.*`)
- `CFACTORY_API_KEYS` — `"<key>:read,write;<key2>:read"`; empty = DENY unless `CFACTORY_API_DEV_OPEN=true`.
- `CFACTORY_API_KEY` (frontend) — the bare key nginx injects.
- `CFACTORY_PUBLIC_API_URL` — shown on `/settings/token` as the editor API URL.
- `CFACTORY_OIDC_ISSUER` / `CFACTORY_OIDC_AUDIENCE` — who the audit trail names
  (above). Both unset = `unattributed:key-<digest>`.
- `CFACTORY_AIFACTORY_GRANTS` / `CFACTORY_AIFACTORY_REGISTRY` — AIFactory service keys CFactory sends to AIFactory (scopes `grants:read` and `registry:read`), not cockpit keys; see `docs/dev/environment-reference.md`.
- `CFACTORY_INVESTIGATIONS` (Helm `config.investigations`) — `off` (default) | `on` | `drain`; gates investigation routes and MCP tools (requires real write keys, refuses dev-open, single-tenant only; rollback `on` -> `drain` -> `off`).

**Extension settings**
- `factory.cfactoryUrl` — the API base URL (the direct-to-backend host).
- `factory.cfactoryToken` — pasted token (or use **Factory: Set CFactory Token**).
- `factory.keycloak.issuerUrl` / `factory.keycloak.clientId` — OIDC path only; leave blank to use a pasted token.

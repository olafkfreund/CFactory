# Multi-Tenant Mode

CFactory can partition work items and the cockpit APIs by tenant. The feature is
gated behind a single flag and is **off by default**: CFactory is local-first,
and a single-operator deployment should never pay for (or misconfigure) tenancy
it does not have.

## The flag

**`CFACTORY_MULTI_TENANT`** (Helm `config.multiTenant`, default `false`)

| | Off (default) | On |
|---|---|---|
| Tenant resolution | Always the single implicit `default` tenant; headers are ignored | Resolved per request from `X-Tenant-Id`, falling back to `default` when absent/blank |
| Reads (`/api/workitems`, cockpit APIs) | Unscoped — exactly the pre-#172 behaviour | Filtered to the resolved tenant |
| Writes | Stamped `default` | Stamped with the resolved tenant |

## Live updates and live reads

With the flag on, these are limited to the caller's tenant too: the `/api/ws`
pushes (snapshot, work item and progress), `GET /api/progress`,
`GET /api/live-agents` and its console WebSocket, the copilot's board, and the
MCP work item, timeline, rollup and anomaly reads.

An event creates a new work item only with a factory key: a browser key, or an
unsigned event under `CFACTORY_EVENTS_AUTH_MODE=warn`, gets 403 for a key the
caller's tenant does not have yet. Sign every producer before turning the flag on.

## Cards and events with no tenant

Card keys are numbered per tenant, so two tenants can both have `FCT-1`. The
progress poll carries no tenant. Once it has found a card, it reads and writes it
as that card's tenant only.

An upstream socket with no org binding is the `default` tenant's: its events
reach only that tenant's work items and cards. That is the socket opened with the
factory's primary key, and one opened with an `..._ORG_TOKENS` entry that names
no tenant.

A work item is unique per tenant and correlation key, so two tenants can each
have one for the same key.

An event that names no tenant (an unbound socket, or `POST /api/events` without
`X-Tenant-Id`) is refused when another tenant's item shows that task, or when
another tenant had the key first, unless it is `default`'s own run: `default`'s item already shows that task, or a card of
`default` sent it. The socket drops and logs it; the REST call answers 409.

For another tenant to get live updates over a socket, give it an org binding:
`CFACTORY_PFACTORY_ORG_TOKENS`, `CFACTORY_AIFACTORY_ORG_TOKENS` and
`CFACTORY_TFACTORY_ORG_TOKENS` take `tenant=key` entries, comma separated, one
socket each. A key equal to the primary key is ignored, so the primary key cannot
be bound. Without a binding, that tenant's work items change through
`POST /api/events` with its `X-Tenant-Id`. `POST /api/refresh` and the progress
poll read the upstreams with the primary key, so they reach that tenant only if
the primary key can see its tasks.

The upstream decides what a socket hears from its key, so the primary key should
be one the upstream binds to the `default` tenant's org. A service-wide primary
key also hears other tenants: `default` then gets its own copy of a work item
whose key it hears first, before the owning tenant has it. Events for a key that
another tenant had first are dropped, as above. The bound sockets still update
their own tenants' items and cards.

The progress poll, `POST /api/refresh`, the live agent list and the agent
console read the upstreams with the primary key. Each upstream task goes to the
item that already shows that task id (`default`'s first), else to `default`'s
item, which the poll creates when it is missing. So another tenant sees live
progress and a console only for tasks its own item has recorded from its bound
socket or `POST /api/events`. A primary key that lists another tenant's task
before that tenant's item records it files the task under `default`, and it
stays there. The poll also follows only the newest task per key, so with such a
primary key one tenant's task can hold back another's. Bind the keys as above. `GET /api/progress` keeps one record per
correlation key, so for a shared key it shows the last task polled.

Work items that already exist for a tenant may be owned by `default`. Before or
right after adding the binding, list the tenant's correlation keys, one per line,
and run the command below. A key the tenant already has is left alone.

```
CFACTORY_DATABASE_URL=... PYTHONPATH=apps/backend \
  python scripts/retenant_work_items.py --tenant <tenant> --keys-file keys.txt
```

If cards in more than one tenant claim one correlation key, an event settles a
card only when exactly one of them sent that run. Otherwise no card changes and
the backend logs `no card settled for shared correlation key`.

The background issue poll is the `default` tenant's: it reads and writes only
that tenant's cards.
An issue that only another tenant's card tracks is no longer synced by this poll.
If a repository of `default` holds that issue, it can appear as a new card in
`default`.

## `X-Tenant-Id` resolution

CFactory never trusts the browser for tenancy. The header is injected by the
infrastructure in front of it:

1. The user's **Keycloak group** maps to a `tenant` claim on their access token.
2. **oauth2-proxy** (alpha-config) injects that claim as an `X-Tenant-Id`
   request header on every proxied request (see factory-gitops#13).
3. In multi-tenant mode the backend resolves the tenant from that header;
   absent or blank resolves to `default`.

With the flag off, the header — whatever a client sends — is ignored entirely.

## Audit trail and refresh

Each entry written with multi-tenant on records a tenant. A dispatch records the
tenant of its card, whichever way the event that caused it arrived.

- `GET /api/audit` lists the caller's own tenant's entries.
- The `default` tenant is the deployment's administrator. It also sees the
  entries that no tenant owns: those written before the tenant column, or with
  multi-tenant off, and a failed git install callback: that route has no
  login, so it never takes a tenant from a request header.
- `GET /api/audit/chain` covers every tenant's rows, so only the `default`
  tenant may read it; others get 403. The hash chain is one chain.
- `POST /api/refresh` answers other tenants with no counts.

A caller without a tenant claim resolves to `default`, so give every tenant user
the claim. The column is Alembic revision `b4f7a1c92d35`, or the store adds it on
startup.

**Do not roll back to an older image.** It does not know revision `b4f7a1c92d35`
and will not start. Never downgrade that revision on a database that holds
entries with a tenant: the tenant is signed, so dropping the column makes those
entries read as `mutated` for good. To undo the behaviour, keep the migration,
the column and `tenant_id` in the entry signature.

## Schema migration

The `work_items.tenant_id` column arrives by either of two equivalent paths:

- **Alembic**: revision `a7c3f2e19b40` (for deployments that run migrations).
- **Init-time guard**: on startup the store inspects the live schema and adds
  the column (backfilled to `default`, plus its index) if missing — so a
  deployed sqlite upgrades itself on the next restart.

Both are idempotent; existing rows land in the `default` tenant either way, so
flipping the flag later does not orphan pre-existing data for the first tenant.

Revision `c3a8f1d70e54` (#710) replaces the unique index on `correlation_key`
with one on `(tenant_id, correlation_key)`. Only indexes change; no row does.
The same init-time guard covers a database that was stamped without running it.

**Rolling back to an older image** needs a downgrade first, because an older
image does not know the revision and does not start. Stop the backend, then run
this with the new image:

```
cd apps/backend && CFACTORY_DATABASE_URL=... alembic downgrade b4f7a1c92d35
```

It refuses, changing nothing, while two tenants share a correlation key; remove
or rename one of those rows first. A database that has no `alembic_version` table
cannot be downgraded this way, and needs no downgrade.

## Operator flip steps

1. **Keycloak**: put users in per-tenant groups and add a mapper that emits the
   group as a `tenant` claim on the access token.
2. **oauth2-proxy**: switch to alpha-config with a claim-to-header injection of
   `tenant` as `X-Tenant-Id` (factory-gitops#13 has the working config).
3. **CFactory backend**: set `CFACTORY_MULTI_TENANT=true` (Helm
   `config.multiTenant=true`) and roll out. The schema guard applies the
   `tenant_id` column on startup if the alembic revision has not run.
4. **Verify**: requests carrying different `X-Tenant-Id` values see disjoint
   work-item lists; requests without the header see the `default` tenant.

Turning the flag off again is the reverse of step 3 only: unset the flag and behaviour
returns to single-tenant. The column stays (harmlessly) in place. If two tenants
used the same correlation key meanwhile, both items are listed, and an action on
the key takes the oldest.

## Known ceilings

Documented, deliberate, and tracked for when a second tenant onboards:

- **Live state needs a work item row.** Progress and live agents are shown to
  the tenant that owns the row for their correlation key. A key with no row has
  no owner, so no tenant sees it until an event or a poll creates the row. Progress
  recorded on a row that was since deleted and recreated is not shown either.
- **No API keys, no ownership.** With no keys configured (dev-open) any caller
  can create a work item for any tenant.

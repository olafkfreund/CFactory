---
status: approved
issue: 636
intent: intent/2026-12-22-636-live-push-project-visibility.md
---

# Spec: work items, live pushes and sockets respect project visibility

One rule decides which project a work item belongs to. #623 (REST reads) and
#636 (pushes and sockets) both use it. Code references are to `dev` as merged
into this branch (`a9a29c0`).

## Read this first: the rule maps nothing today

Measured on the live deployment on 2026-12-22, read-only, counts only:

| What | Count |
| --- | --- |
| Work items | 141 |
| Work items with a repository on any factory slice | **0** |
| Work items with a card carrying the same `correlation_key` | **0** |
| AIFactory `/api/tasks` rows with a non-empty `repo` | 0 of 43 |
| PFactory `/api/plan/sessions` rows with a `repo` field | 0 of 52 |
| TFactory `/api/tfactory/tasks` rows with a `repo` field | 0 of 54 |
| Connected repositories with an AIFactory project id | 63 of 63 |
| Work items with a PFactory slice | 115 |

So in grants mode every existing item is visible to org admins only, and new
items become visible to others only when factories start reporting a
repository. The connected-repository side of the mapping is complete; the
work-item side is empty.

Why it is empty:

- PFactory and TFactory list rows have no repository field. AIFactory has one
  and it is empty (factory `dev`: AIFactory `9197c6cc`, PFactory `595624e0`,
  TFactory `7f40233b`).
- The intent says completion events carry no repository. That was wrong.
  AIFactory events carry `correlation.repo` and TFactory events a top-level
  `repo`; `CompletionEvent` declares neither, so CFactory drops both. PFactory
  events carry none. How often the two send a value cannot be measured from
  stored data.
- An event write rebuilds a service slice without `repo`
  (`store._apply_terminal_or_scalar`), and a poll that sees no status change
  does not write it back.

## Design

### 1. The mapping rule

A new column `work_items.repo_reports` records, for each writer of an item
(`service:task_id`), the repositories that writer has reported; the list is
empty when it reported none. Every write path records its writer: poll,
`/api/refresh`, upstream feed and `POST /api/events`, including a poll that
changes nothing else. Entries are only ever added.

An item belongs to project P when all of these hold:

1. every writer has reported at least one repository;
2. every reported repository matches a connected repository of the tenant
   (path, case-folded; provider too when the report carries a `provider:`
   prefix) that has an `aifactory_project_id`;
3. all of them give the same P.

Anything else has no project, and `CardAccess.project_visible(None)` already
means org admins only (`access.py`). There is no second authorization model.

"Every writer" is deliberate. A card key chosen by a caller becomes the
correlation key when the card runs, so "any reported repository" would let a
later task attach one to an item that had none and open its earlier content.

Rows that exist at migration get a writer `legacy` with no repository, so they
stay admin-only. The repository-to-project table is read from
`CardStore.repositories()` after the same registry refresh that
`projects.list_projects` does.

### 2. Where a repository may come from

- List rows (`repo`, already read by the three adapters) and upstream feeds:
  CFactory's own authenticated calls.
- Events: `CompletionEvent` gains `repo`, taken from the top level or from
  `correlation.repo`. Regenerate the API contract.
- In grants mode `POST /api/events` refuses `cockpit`-scoped keys (403), as
  MCP already does. Only factory keys write events.
- An event accepted without a valid key (`events_auth_mode=warn`, the current
  default) records its writer with no repository. It can hide an item, never
  open one.

### 3. REST reads (#623), before or together with the pushes

`WorkItemStore.restricted(predicate)` filters `list()` and `get()`, next to
`scoped(tenant)`. One dependency, `visible_store_dep`, builds it from
`store_dep` and `card_access_dep`. A hidden item is omitted from lists, and by
key it answers exactly like an unknown one.

| Route | Change |
| --- | --- |
| work items (list, get, timeline, process, evidence), search, needs-you count, rollups, tokens, tokens by worker, worker progress, cost routing, anomalies, activity | use `visible_store_dep` |
| `POST /api/copilot/ask` | gets the restricted store; today it reads the global one |
| `GET /api/progress` | keep only keys the restricted store can `get` |
| `POST /api/actions/propose` | restricted store |
| `POST /api/actions/execute` | item visible and `member` on its project; org admin when it has none |
| `GET /api/live-agents` | keep only keys the restricted store can `get` |
| `GET /api/audit`, `/api/audit/chain` | org admin only in grants mode: entries name work items |

Process detail already starts with `store.get` and passes that store to its
child-item lookups, so the restricted store covers them. MCP does not change: it already refuses
`cockpit` keys, and other keys are key-only callers.

With `multi_tenant` off, `resolve_tenant` always returns the default tenant,
so grants mode needs no extra tenant scoping for these reads.

### 4. Sockets

**Identity.** Split `card_access_dep` into "who is this" (verified claims to
tenant, email, expiry) and "what may they see" (grants lookup). REST and
sockets share both. The socket reads `X-Forwarded-Id-Token` on upgrade, which
nginx already sends. No ticket endpoint.

- `cockpit` key without a verified token: close 1008.
- Key-only caller, or tenant without a grants binding: unchanged.

**Origin.** In grants mode, a `cockpit`-key upgrade must have an `Origin`
whose host equals the request `Host` host, or is on the CORS allow list.
Otherwise close 1008.

**Each push.** `ConnectionManager` keeps the identity per connection. The
snapshot, work-item and progress messages are filtered with the section 1
rule; a progress record with no work-item row is admin-only. Per broadcast,
access is resolved once per identity, off the event loop and concurrently, and
the repository table is read once. Grants are cached for 60 s (`grants.py`).
When they cannot be read, nothing is sent to that socket; the failure is
remembered for 10 s so one unreachable lookup does not stall every push.

**Expiry.** The socket closes (1008) when the token expires. The cockpit
reconnects by itself.

**Agent console** (`/api/live-agents/{key}/ws`). It opens only when the item
is visible and the resolved `aifactory:<spec_id>` is one of its recorded
writers. Otherwise it answers exactly like an unknown key (4404, same reason).
The decision is re-checked while frames flow and kept at most 5 s; losing
access closes it the same way, and it closes at token expiry.

### 5. Multi-tenant push gap (O5)

Split into #661, which needs none of this and can ship first. The filtering
here must keep the tenant limit and take the tenant from the row.

### Order

1. Column, rule, event field and event trust (migration: heavy tier).
2. REST reads.
3. Sockets. Never merged before step 2.

Before grants mode is enabled anywhere, check on the cluster that the
forwarded ID token is unexpired at upgrade and on REST calls, and that the
`Origin` check passes behind the auth proxy. Neither has been tested.

## Alternatives rejected

- **The card link (`correlation_key` to `card.project_id`), alone or as the
  intent's fallback.** The intent allows it on top of the repository rule if
  too few items carry a repository. That condition is met, but it also maps 0
  of 141, and it needs two further rules about who may set or claim a key.
- **Any reported repository, all agreeing.** Shows more to members, at the
  claim risk in section 1. See question 1.
- **`project_id` from the factory.** Only AIFactory's is a CFactory project
  identity, and the approved rule is the repository.
- **Ticket endpoint for socket identity.** The header already arrives.
- **Check grants only at connect.** A removed person stays subscribed.
- **Filter in the frontend.** Not an access control.

## Risks

- **Members see close to nothing.** With today's factories, any item with a
  PFactory or TFactory writer stays admin-only, because neither list reports a
  repository. Enabling grants mode before that changes empties the work-item
  views for non-admins.
- A factory takes the repository partly from task input, so a person can make
  an item only they write appear in another project. It shows that project
  their content; it does not show them anything.
- A report carries a path, not a host. A repository on an unconnected host
  with the same path as a connected one would match it.
- A card still mirrors the status of the work item its key names. That is card
  write-back, not a work-item read, and this spec does not change it.
- Every push now costs a filter per connection. Grants and the repository
  table are reused within a broadcast.

## Verification

- O1: two people with different projects and one admin on `/api/ws`: snapshot,
  work-item and progress messages hold only what the rule allows. Unit tests
  of the rule: no writer repository, one writer without one, unmatched, two
  projects, `legacy`.
- O2: list and console tests; a hidden key and an unknown key give the same
  close code and reason; a console closes after access is removed.
- O3: `cockpit` key without token closes 1008; a failing grants lookup sends
  nothing; a foreign `Origin` closes 1008.
- O4: tenant mode, org admin and key-only callers receive the same payloads as
  before; existing tests stay green.
- O5: tests in #661.
- O6: with a fake clock, pushes stop within 60 s of a removed grant and the
  socket closes at token expiry.
- #623: one test per route in the section 3 table (hidden item omitted or
  404); a `cockpit` key gets 403 on `POST /api/events` in grants mode; an
  unauthenticated event records no repository.

## Questions for the owner

1. **Strictness.** **Recommended:** every writer must report (section 1). The
   looser rule, "at least one reported and all agree", would show
   PFactory-planned items once their AIFactory build reports, but lets a later
   task open an unmapped item.
2. **Factory changes.** The intent expects none, but without them non-admins
   see almost nothing. **Recommended:** file follow-ups (PFactory: send the
   repository in events and list rows; TFactory: add it to list rows;
   AIFactory: find why list rows are empty) and leave grants mode off until
   they land.
3. **Fallback.** **Recommended:** do not add the card link, although the
   measurement meets the intent's condition for it, because it maps nothing
   today.

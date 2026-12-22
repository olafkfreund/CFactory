---
status: approved
issue: 636
spec: spec/2026-12-22-636-live-push-project-visibility.md
tiers:
  1: "heavy - schema migration and concurrent writers of the access data"
  2: "heavy - decides what a report may be trusted for"
  3: "heavy - access control on REST reads and on writes to factories"
  4: "heavy - access control and identity on the live feed, concurrency"
  5: "heavy - access control on the agent console"
  6: "standard - docs, contract check and model evidence, several files"
reviewers:
  - codex  # plan review of this draft: security and migration
  - codex (diff)  # Claude implements every step, so another provider reads the diff
files:
  - apps/backend/cfactory/visibility.py  # new
  - apps/backend/cfactory/store.py
  - apps/backend/migrations/versions/e1a6c3f0b636_work_items_repo_reports.py  # new
  - apps/backend/cfactory/models.py
  - apps/backend/cfactory/upstream_ws.py
  - apps/backend/cfactory/routes_events.py
  - tests/test_event_ingest_idempotency.py
  - apps/backend/cfactory/app.py
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/registry.py
  - apps/backend/cfactory/progress.py
  - apps/backend/cfactory/access.py
  - apps/backend/cfactory/routes_workitems.py
  - apps/backend/cfactory/routes_actions.py
  - apps/backend/cfactory/routes_copilot.py
  - apps/backend/cfactory/copilot/service.py
  - apps/backend/cfactory/ws.py
  - apps/backend/cfactory/routes_ws.py
  - apps/backend/cfactory/routes_live_agents.py
  - apps/backend/cfactory/live_agent_proxy.py
  - apps/backend/cfactory/live_agents.py
  - openapi.yaml
  - docs/guides/token-gated-api.md
  - tests/test_visibility.py  # new
  - tests/test_visibility_routes.py  # new
  - tests/test_visibility_sockets.py  # new
  - tests/test_copilot.py
  - tests/test_progress.py
  - tests/test_upstream_ws.py
  - tests/test_ws_broadcast.py
  - tests/test_live_agent_proxy.py
  - tests/test_store.py
  - tests/test_notes_publication_store.py  # sole-head pin
  - tests/test_investigation_store.py  # sole-head pin
  - verify/ledger.tsv
  - verify/history.tsv
  - intent/2026-12-22-636-live-push-project-visibility.md
  - spec/2026-12-22-636-live-push-project-visibility.md
  - plan/2026-12-22-636-live-push-project-visibility.md
dependencies: []
---

# Plan: work items, live pushes and sockets respect project visibility

Covers #636 and the work-item half of #623. #661 (tenant limit on every push)
is separate and can ship first.

## Approved decisions (from the spec, carried over)

**The rule.** `work_items.repo_reports` (JSON) holds, per writer
`"<service>:<task_id>"`, the repositories that writer reported; an empty list
when it reported none. Entries are only added. An item belongs to project P
only when (1) every writer has at least one repository, (2) every reported
repository matches a connected repository of the tenant (path, case-folded;
provider too when the report has a `provider:` prefix) that has an
`aifactory_project_id`, and (3) all give the same P. Anything else has no
project: org admins only (`CardAccess.project_visible(None)`). No second
authorization model, no `correlation_key` card link, no `project_id` from a
factory.

**Sources.** Poll rows, `/api/refresh`, upstream feeds, and `POST /api/events`
(`repo` top level, else `correlation.repo`). An event accepted without a valid
key (warn mode) records its writer with no repository. In grants mode
`POST /api/events` answers 403 to a `cockpit`-scoped key.

**Reads.** A restricted store filters `list()` and `get()`; a hidden key
answers exactly like an unknown one. `/api/actions/execute` needs `member` on
the item's project, org admin when it has none. `/api/audit` and
`/api/audit/chain` are org admin only.

**Sockets.** Identity from `X-Forwarded-Id-Token` on upgrade, no ticket
endpoint. A `cockpit` key without a verified token closes 1008. A
`cockpit`-key upgrade needs an `Origin` whose host equals the `Host` host, or
is on the CORS allow list. Snapshot, work-item and progress messages are
filtered per connection; a progress record with no work-item row is
admin-only. Access is resolved once per identity per broadcast, off the event
loop and concurrently; the repository table once. Grants unreadable: nothing
is sent to that socket, remembered for 10 s. The socket closes when the token
expires. The console opens only when the item is visible and
`aifactory:<spec_id>` is one of its writers, else 4404 `no live agent for key`;
it is re-checked while frames flow, kept at most 5 s.

**Rollout.** Grants mode stays off until PFactory#1224, TFactory#1828 and
AIFactory#2364 are done. Today 0 of 141 items would map.

Tenant mode (no grants binding), org admins and key-only callers receive what
they receive today.

## Decisions made while planning (pre-approved, safest option)

- **D1. SQL NULL in `repo_reports` is read as `{"legacy": []}`; no data
  backfill.** `legacy` can never gain a repository (real writer ids contain
  `:`), so those rows stay admin-only. A backfill would miss rows written by
  an older replica or during a rollback.
- **D2. Every write of content records its writer in the same transaction,
  and both upsert paths lock the row.** `upsert_snapshot` reads without a lock
  today; a lost update to a JSON column would drop a writer with no repository
  and open the item.
- **D3. The poll records every listed task on an existing row, not only the
  ones it hydrates.** A task that lost the row to a newer one still sends
  progress under the key.
- **D4. A live-agents entry and a progress record are shown only when their
  own writer is recorded on the visible row**, as the console requires. The
  hub and the agent list outlive a deleted or re-keyed row; the key alone
  would show another project's task to the members of its replacement. A
  progress record is published after that write and also carries the row's
  `created_at`, which must still match.
- **D5. In grants mode a non-admin `execute` must equal a fresh proposal**
  (target, method, endpoint, payload, follow-ups). Today the endpoint in the
  request body is run with the service token, so checking the key alone would
  bound nothing.
- **D6. "Grants mode" is per tenant: OIDC issuer set, keystore not open, and
  `grants_binding(tenant)` present.** Elsewhere the new code is not entered,
  so no tenant-mode caller gets a new 401, 403 or 503.
- **D7. A path that matches connected rows with different or missing project
  ids has no project.**
- **D8. An untrusted event (accepted in warn mode, with the keystore
  dev-open, or sent with a `cockpit`-scoped key, which is a browser key) also
  records the writer `unauthenticated`, with no repository.** Without grants a
  cockpit key still gets 200, but its report is not trusted after a rollout.
  No real writer id lacks `:`, so the row stays admin-only for good. Without
  it, such an event could use an authenticated writer's id and put content
  into a visible item. Consequence: a factory that posts events without a key
  hides its own items, so check the unauthenticated-event warning count before
  grants mode is enabled.
- **D9. `retenant` also records the writer `retenant`, with no repository.**
  Otherwise old reports would be matched against the new tenant's repository
  table. Moved rows are admin-only.
- **D10. For a grants non-admin, `/api/refresh` polls as before and answers
  `{"refreshed": {}}`.** The per-factory counts describe hidden items. Not in
  the spec's route table.
- **D11. For grants non-admins the store is scoped to the caller's tenant even
  with multi-tenant off.** The spec says no scoping is needed there; rows left
  from another tenant (retenant, or multi-tenant switched off) would be judged
  with the default tenant's grants. `CardAccess` store dependency does the
  same (`authorized_cards_store`).
- **D12. A pushed item is re-read at send time.** A grants socket gets what
  its restricted store returns for the key now, never the object built before
  an `await`, so content and authorization come from one row version.
- **D13. A bound registry whose last refresh failed gives an empty repository
  table**, so non-admins see nothing until a refresh succeeds.
  `registry_projects` returns the previous projects on failure, which would
  keep a moved repository in its old project indefinitely.
- **D14. `CompletionEvent.repo` is input only (`exclude=True`).** It is never
  stored in the timeline or serialized, so unrestricted payloads do not change.
- **D15. For a registry-bound tenant a connected row maps to P only when the
  fresh registry snapshot lists that repository under P** (the test
  `projects._registry_project_view` uses). Reconciliation moves only rows with
  `source == "registry"`, so a manually added row can keep an old project.
  Manual links the registry does not list are admin-only. The list and its
  freshness are one observation: `registry_projects(..., fresh_only=True)`
  returns `[]` for a stale snapshot from inside the snapshot lock, so an old
  list cannot be paired with a newer refresh.
- **D16. Every store method that reads a row and then writes or deletes it
  locks first** (`BEGIN IMMEDIATE` on SQLite, `with_for_update` on the read).
  Otherwise `distrust_all` or `retenant` can overwrite a new writer, and
  pruning can delete a completion committed after its read. This includes
  `delete` with or without `expected`. The lock makes each method decide on
  the current row; it does not change what pruning discards. As today,
  `prune_duplicate_stages` clears a re-keyed task's orphan stage and deletes
  an emptied row, also when a completion for it committed just before. A
  row's content and its reports go together, so a row created again later
  holds only what was written afterwards, by the writers it records; D8, D9
  and `distrust_all` therefore last for the life of the row.
  `distrust_all` covers the rows present when it reads; a later insert comes
  from new code, which records its writer (Rollback requires every old writer
  gone first). The deployment is SQLite; PostgreSQL row locking is not
  exercised by the tests.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 `/api/ws` sends only visible projects' items and progress | `tests/test_visibility_sockets.py`: two members and an admin | pre-merge |
| O2 live agents list and console show only visible agents | `tests/test_visibility_sockets.py` and `tests/test_live_agent_proxy.py`: hidden equals unknown | pre-merge |
| O3 cockpit socket without identity refused, nothing sent without grants | `tests/test_visibility_sockets.py`: 1008 cases, failing grants | pre-merge |
| O4 tenant mode, org admins, key-only callers unchanged | full suite green, plus same-payload tests in `test_visibility_routes.py` | pre-merge |
| O5 no push reaches another tenant | #661's cross-tenant tests (event and progress pushes), and the step 4 grants-viewer test, pass on `dev` with both changes merged | post-merge |
| O6 removed access stops pushes in 60 s, socket closes at token expiry | `tests/test_visibility_sockets.py` with a fake clock | pre-merge |

## Steps

Line numbers are `dev` at `20e1457`, merged into this branch. All steps are
done by the manager in order, in one PR to `dev`; step 4 and 5 must never
merge without step 3. Each heavy step starts with its failing test.

1. **Column, writers, rule.**
   - `store.py`: `WorkItemRow` (368-402) gains
     `repo_reports: Mapped[dict | None] = mapped_column(JSON, nullable=True)`.
     Not added to `to_model()` / `WorkItem`.
   - `store.py` (405-451): extend the `_ensure_tenant_column` guard pattern
     with one that adds `repo_reports` via `add_column_ddl`.
   - New migration `e1a6c3f0b636_work_items_repo_reports.py`,
     `down_revision = "4a9f3e6b21c8"`: add the nullable column; downgrade drops
     it.
   - `tests/test_notes_publication_store.py` (98) and
     `tests/test_investigation_store.py` (123) pin the sole alembic head: move
     both to `e1a6c3f0b636`, keeping the single-head check.
   - `store.py`: helper `writer_id(service, task_id)` and
     `_record(row, writer, repo) -> bool`: `None` becomes `{"legacy": []}`
     (a newly constructed row starts at `{}`), add the writer, append a
     non-empty string repo, never remove. When only `repo_reports` changes,
     `flag_modified(row, "updated_at")` so `onupdate` does not restart the
     stall clock (#105).
   - `upsert_from_event` (476-536): new keyword `trusted: bool = True`; record
     `writer_id(...)` with `event.repo if trusted else None` before the
     heartbeat early return. A duplicate stays a no-op.
   - `retenant` (742-765): record `("retenant", None)` on each moved row (D9).
   - `upsert_snapshot` (538-634): `BEGIN IMMEDIATE` on SQLite and
     `for_update=True` as `upsert_from_event` does; record `state.repo` before
     the `unchanged` / `superseded` early return.
   - `store.py`: `record_writers(items)` - one locked transaction per item,
     existing rows only; `reports(keys) -> {key: repo_reports}`;
     `restricted(predicate)` - a copied view whose `get()` (732) and `list()`
     (737) drop rows where `predicate(row.repo_reports)` is false. `reports()`
     and `version()` apply it too. Upserts are not filtered.
   - `store.py`: `version(key) -> (created_at, updated_at, repo_reports) |
     None` (every content write moves `updated_at`) and
     `delete(key, expected=None)` (767-781): with `expected`, delete only if
     the locked row still has that version, else return False. The read takes
     the lock with or without `expected`.
   - `store.py`: `distrust_all(writer)` records `writer` with no repository on
     every row, keeping what is there (used by Rollback).
   - `store.py` (D16): `retenant` (742-765), `distrust_all`,
     `reconcile_snapshot` (636-660), `prune_dead` (662-702) and
     `prune_duplicate_stages` (704-730) take the same lock before reading, so
     each decides on the current row.
   - New `visibility.py`: `repo_table(cards, settings)` (when
     `settings.registry_binding(cards.tenant)`, call `registry_projects(...,
     reconcile=cards.apply_registry, fresh_only=True)` first; then `cards.repositories()` joined to `cards.connections()` for the
     provider; when the registry is bound, a row keeps its project only if the
     returned list has it under that project, matched with
     `reconcile.match_repository`, D15; a stale snapshot returns `[]`, so the
     table is empty, D13), `project_of(reports,
     table)`
     and `restrict(store, access,
     tenant, cards, settings)`: tenant mode and org admins get `store` itself,
     before any repository or registry read; everyone else gets
     `store.scoped(tenant).restricted(...)` (D11).
   - `registry.py` (106-136): `registry_projects` gains `fresh_only: bool =
     False`; when true it returns `[]` if `snapshot.stale`, decided under
     `snapshot.lock` with the copy. Other callers are unchanged.
   -> verify by `tests/test_visibility.py`: no writers; `None`; `legacy`; one
   writer without a repo; unmatched; two projects; same path on two rows with
   different or no project; provider prefix match and mismatch; a URL-shaped
   value; `retenant` with the same path in both tenants is admin-only; a
   conditional delete after a new writer, and after a new completion from the
   same writer and repository, returns False and the completion survives; a
   registry that succeeds and then fails past its TTL maps nothing, and
   `fresh_only` then returns `[]` while the default still returns the old list;
   `distrust_all` keeps the earlier reports and hides every row, also after
   later writes; a manually added row the registry moves from project A to B
   maps to neither; an event committing during `distrust_all` and `retenant`
   keeps both writers; a completion committing before `prune_dead` takes its
   lock survives; another service's stage committed before
   `prune_duplicate_stages` takes its lock keeps the row with both writers (the re-keyed
   task's own orphan is still discarded, D16); a no-op poll records a writer and leaves `updated_at`; two
   concurrent writers both survive; `_ensure` guard on a pre-change SQLite
   table. `alembic upgrade head` and `downgrade -1` on a temp database.
   Deps: none. Traps: `created_at`/`updated_at` read back naive; app startup
   runs `bootstrap_schema()` (`db.py`), which upgrades a versioned database to
   head but only stamps an unversioned one, so both the migration and the
   guard are needed.
   Skills: none.

2. **Report sources and trust.**
   - `models.py` `CompletionEvent` (216-): add
     `repo: str | None = Field(default=None, exclude=True)` (D14) and a
     `mode="before"` validator taking `repo`, else `correlation.repo`, from
     the input; a non-string is dropped, never a 422. If #659 has merged, its
     `correlation` field is kept as it is.
   - `upstream_ws.py` `parse_upstream_message` (102-110): pass
     `repo=first(data, "repo", "correlation.repo", "payload.repo",
     "payload.correlation.repo")`.
   - `app.py` `enforce_api_key` (182-189): in the warn branch set
     `request.state.unauthenticated_event = True`.
   - `routes_events.py` `ingest_event` (36-57): 403 when `grants_on` for the
     resolved tenant and the key has the `cockpit` scope, before any write;
     pass `trusted=False` to `upsert_from_event` when `request.state` carries
     the warn-mode flag, `keystore.open` is true, or the key has the `cockpit`
     scope (reachable only without grants). An untrusted event records its
     writer and `unauthenticated`, both with no repository (D8).
   - `access.py`: `grants_on(settings, keystore, tenant)` (D6).
   - `progress.py` `poll_progress_once` (136-190): call
     `store.record_writers(items)` after `hydrate`, for all `items`; it
     returns each row's `created_at`. Build the progress records' `row` from
     it and call `hub.update` only after this write (today 139-141, before
     `hydrate`); the `store is None` path keeps updating, with no `row`.
   - `progress.py` `LiveProgress` (47-53): add
     `writer: str | None` and `row: datetime | None`, both
     `Field(default=None, exclude=True)`, so never serialized; `writer` is set
     by `progress_from_item`. A record missing either is admin-only. The poll
     loop passes it: `manager.broadcast(message, progress=lp)` (218-219).
   - `openapi.yaml` `CompletionEvent`: add nullable `repo` as input. The API
     contract must not change (`dump_api_contract.py --check`).
   -> verify by `tests/test_visibility.py`: both event shapes and both at
   once; warn-mode and dev-open events record no repo; an untrusted event
   under a trusted writer's id, in both orders, leaves the item admin-only; a
   cockpit-key event accepted without a binding stays admin-only once the
   binding is added on the same database; the timeline of an item whose events
   carried a repo has no `repo` key, over REST and `/api/ws`; progress is not
   in the hub before its report is committed;
   cockpit key 403 in grants mode and
   200 without a binding; upstream frame records a repo; a non-owner listed
   task is recorded. `tests/test_upstream_ws.py`, `tests/test_progress.py`,
   `tests/test_event_ingest_idempotency.py` stay green.
   Deps: 1. Traps: `models.py` is covered by the model evidence (step 6).
   Skills: none.

3. **REST reads and actions (#623).**
   - `access.py`: split `card_access_dep` (55-90) into
     `identify(...) -> Identity | None` (tenant, email, token expiry; raises
     401 for a `cockpit` key without a token, as today) and
     `access_for(settings, identity, transport)`; `card_access_dep` keeps its
     behaviour and errors.
   - `visibility.py` (not `api_deps.py`, which `access.py` imports):
     `visible_access_dep` returns `TENANT_ACCESS` unless `grants_on`, else
     what `card_access_dep` returns; `visible_store_dep` =
     `restrict(store_dep, access, tenant, cards_store_dep, settings)`.
   - `routes_workitems.py` (34-232): every `Depends(store_dep)` becomes
     `visible_store_dep` (list, search, needs-you, rollups, tokens, by-worker,
     worker progress, cost routing, anomalies, evidence, timeline, process,
     get). `/api/progress` (135), for non-admin grants callers, keeps a record
     only if its `writer` is in `store.reports([key])[key]` and its `row`
     equals that row's `created_at` (D4).
   - `routes_events.py` `refresh` (76-118): for a grants non-admin, poll and
     broadcast as now but answer `{"refreshed": {}}` (D10).
   - `routes_actions.py`: `propose` (122) and activity (293) use
     `visible_store_dep`. `execute` (149), first thing and before
     `_pause_refusal`, for grants non-admins:
     1. `seen = visible.version(key)`, 404 when none;
     2. `require_project(project_of(seen reports), "member")`;
     3. `propose(visible, kind, key, note=payload.get("feedback") or
        payload.get("reason"))`;
     4. `visible.version(key) == seen`, else 409 (the proposers read the row
        again);
     5. the proposal equals the request on `target_service`, `method`,
        `endpoint`, `payload` and `follow_ups`, else 403 (D5).
     The `delete_task` local removal (195-197) passes `seen` as `expected`, so
     a row changed or replaced during the upstream call survives.
   - `routes_actions.py` `audit` (231) and `audit_chain` (274): org admin when
     `grants_on` (via `visible_access_dep`).
   - `routes_copilot.py` (28) takes `visible_store_dep` and
     `copilot/service.py` `Copilot.ask(question, store=None)` uses it instead
     of the global store.
   -> verify by `tests/test_visibility_routes.py`: one test per route above
   (hidden item omitted or the same status and body as unknown); member,
   viewer, admin, key-only and tenant mode; `execute` with another task's
   endpoint under a visible key is 403 and sends nothing upstream; a row
   replaced, or given a new completion by the same writer, during a delayed
   upstream delete survives; a row replaced between the membership check and
   the proposal is 409 with no upstream write; a retained row of
   another tenant is hidden with multi-tenant off; `/api/refresh` gives a
   non-admin no counts; unrestricted callers make no repository or registry
   read; grants down is 503 with no data.
   Deps: 1, 2. Traps: the `{correlation_key:path}` catch-all stays last
   (#603); `copilot` tests override `copilot_dep` with their own store.
   Skills: none.

4. **Live feed.**
   - `config.py` / `app.py` (150-154): move the CORS origin list into one
     function both use.
   - `visibility.py`: `Viewer(identity, store, cards, settings, transport)`;
     `authorize_socket(websocket, ...) -> (rejected, viewer | None)`, run
     only after `reject_unauthorized_ws` (the READ-key check stays first on
     both socket routes) (tenant
     from `X-Tenant-Id` through `resolve_tenant`; not `grants_on`: no viewer;
     401 from `identify` or a bad `Origin`: close 1008; key-only: no viewer);
     `filter_for(viewers, message, progress)` - a `snapshot` is rebuilt from the
     viewer's store `list()` and a `workitem` from its `get(key)`; the passed
     content is never forwarded (D12). `progress` goes to a non-admin only if
     the record's `writer` and `row` match the visible row (D4), to an org
     admin as today. Any other type is dropped. Access per `(tenant, email)` once with
     `asyncio.gather` over `run_in_threadpool`, table once per tenant,
     `GrantsUnavailable` remembered 10 s, any error means send nothing.
     Token verification also runs in the threadpool.
   - `ws.py` (15-40): keep viewers beside `_active`; `connect(..., viewer)`;
     one `send`/`broadcast` path - unfiltered clients first, then viewers
     through `filter_for`; an expired viewer is sent nothing.
   - `routes_ws.py` (20-50): use `authorize_socket`, `store_dep`,
     `cards_store_dep`, `keystore_dep`, `action_transport_dep`; send the first
     snapshot through `manager.send`; wrap the receive loop so it closes 1008
     at token expiry.
   -> verify by `tests/test_visibility_sockets.py`: O1, O3, O6 cases; foreign
   and missing `Origin` 1008; missing, invalid and scope-less keys 1008 as
   today on both sockets; key reuse (row deleted and recreated for another
   project) between capture and send of a work item and a snapshot, and a
   stale progress record, deliver nothing of the old project; a progress
   record with no row; a grants viewer
   of tenant A gets nothing of tenant B with multi-tenant on; one failing
   identity does not stop the others' pushes. `tests/test_ws_broadcast.py`
   stays green unchanged in meaning.
   Deps: 3. Traps: browsers cannot set headers on a socket; nginx sends
   `X-Forwarded-Id-Token` on upgrades. Skills: none.

5. **Agents.**
   - `routes_live_agents.py` `get_live_agents` (24-55): with
     `visible_access_dep` and `visible_store_dep`, a grants non-admin keeps an
     agent only if `"<service>:<spec_id>"` is in
     `store.reports([key])[key]`; `count` follows.
   - `live_agent_ws` (58-82): `authorize_socket` as above; for a viewer pass
     `allowed(spec_id)` and the expiry to `proxy_agent_console`. `allowed`
     caches the item side (writers and project) for at most 5 s and asks
     `access_for` on every call, which `grants.py` already caches for 60 s:
     no second cache on grants. Any error is false.
   - `live_agent_proxy.py` (113-157): after `resolve_spec_id`, not allowed
     closes 4404 `no live agent for key` before connecting upstream; the pump
     asks `allowed` before each frame and closes the same way; `_bridge` stops
     at token expiry with 1008. No viewer: unchanged.
   -> verify by `tests/test_live_agent_proxy.py` and
   `tests/test_visibility_sockets.py`: hidden and unknown give the same code
   and reason and upstream is never dialled; visible item but unrecorded
   spec_id; with the real grants cache, a mocked grants transport and a fake
   clock, a removed role stops frames within 60 s, and a new repo-less writer
   within 5 s; expiry closes.
   Deps: 4. Traps: the console stays read-only. Skills: none.

6. **Docs, contract, evidence.**
   - `docs/guides/token-gated-api.md` (grants section, near line 92): the rule,
     what non-admins see today, the routes and sockets covered, and the checks
     before enabling grants mode (forwarded token unexpired at upgrade and on
     REST calls; `Origin` passes behind the auth proxy; the three producer
     issues).
   - Commit, then `factory verify run model-cfactory-card-lifecycle --note
     '...'` with the pinned `factory-cli`
     (`docs/guides/planning-board.md`), commit `verify/ledger.tsv` and
     `history.tsv`.
   -> verify by `pytest tests/test_card_lifecycle_model.py` and the contract
   `--check`; and once, rehearse Rollback in a temporary worktree: upgrade a
   temp database with this branch, apply the partial revert, and
   `bootstrap_schema()` on that database returns `upgraded`.
   Deps: 1-5. Traps: history is append-only. Skills: none.

## Post-merge

1. After #661 and this PR are both on `dev`, run its cross-tenant cases and
   `tests/test_visibility_sockets.py` there; then tick O5 on the issue.
2. Grants mode is not enabled by this PR. Before anyone enables it: PF#1224,
   TF#1828 and AIF#2364 done; the two cluster checks in step 6; no
   unauthenticated-event warnings from the factories (D8); an owner decision
   (access setting).

## Tests

In a venv from `apps/backend/requirements.txt` and
`tests/requirements-test.txt` (`authlib<1.10`), with a temporary `HOME`, at
most 6 pytest workers. All must pass:

- `PYTHONPATH=apps/backend pytest -q`
- `ruff check --config ruff.toml apps/backend/cfactory scripts` and
  `ruff format --check --config ruff.toml apps/backend/cfactory scripts`
- `python scripts/ratchet_lint.py --base origin/dev --package
  apps/backend/cfactory --package scripts`, and again with `--tool mypy`
- `PYTHONPATH=apps/backend python scripts/dump_api_contract.py --check`
- `openapi-spec-validator openapi.yaml`
- in `apps/frontend-web`: `npm run typecheck` and `npx vitest run`

## Rollback

Turn grants mode off first: old code has no work-item filter. Then revert the
merge commit, but keep its four schema pieces: the migration file
`e1a6c3f0b636_work_items_repo_reports.py`, the `repo_reports` column on
`WorkItemRow`, its column guard (a restored unversioned database is only
stamped), and the two head pins. Without the migration file the old image
cannot resolve the database's revision and fails at startup. Old code ignores
the column; do not run `downgrade`, which loses the recorded reports. Run
`pytest tests/test_schema_bootstrap.py` on the rollback branch before it is
deployed.

Old code writes content without recording a writer. After a rollback, or a
period with mixed replicas, and before grants mode is turned on: confirm every
replica runs the new code (no old writer left), then run once in a backend pod
`python -c "from cfactory.store import get_store;
get_store().distrust_all('rollback')"`. Reports are kept; every existing row
is admin-only for good.

## Deviations

Implemented by the manager's implementer agent (Claude Sonnet 5.6), all steps.

- Tests were written after the code, not failing first. Checked instead: with
  `restrict` made a no-op, 22 route and socket tests fail.
- `apps/backend/cfactory/live_agents.py` was added to `files:` after the diff
  review: `LiveAgent.repo` (input only) carries what the upstream reports now.
- D15, stricter: a repository two registry projects list (whatever state or
  archive flag the second entry has) has no project.
- D4, stricter: the agent list and the console also judge the repository the
  task reports now, not only the recorded ones. The console reads that live
  repository once, when the socket opens; a later change closes it only after a
  poll records it (then within the 5 s gate). Task process detail and evidence
  media are still judged by the row's recorded reports alone, so a change
  upstream takes effect there at the next successful poll.
- `record_writers` uses one transaction per key, not per item.
- The console takes the token's absolute expiry and checks it before each frame.
- The copilot gets the request's store only under grants, so it is unchanged
  with grants off (multi-tenant included). Under grants an org admin reads their
  own tenant's board.
- `ConnectionManager.broadcast(progress=)` is typed `Any`: the mypy ratchet
  checks a temp copy, which made `LiveProgress` two different types.
- `ws.py` never imports `visibility.py`: it calls `viewers[0].filter_batch`, so
  there is no import cycle (CodeQL).
- `tests/test_copilot.py`, `test_progress.py`, `test_upstream_ws.py`,
  `test_ws_broadcast.py` and `test_store.py` needed no change; their new cases
  are in the three `test_visibility*.py` files.
- The socket `Origin` check compares hostnames only, as planned (nginx forwards
  `Host` without the port), so it does not tell ports or schemes of the cockpit
  hostname apart: that hostname is assumed to serve only the cockpit.
- `origin/dev` with #659 was merged first: it changed `cards.py`,
  `card_intake.py` and `models.py`. MCP stays unchanged (its callers are
  key-only).
- A batch's decision is timed from before filtering. A viewer judged again is
  sent that result without a third look, but only when that second pass took at
  most 60 s (the grants lifetime); a slower one is dropped, so that viewer misses
  that push. When a batch takes over a second to filter, every viewer is filtered
  again, one at a time. The second pass may start on grants already cached, so
  the worst case between a grants read and its send is the cache age plus that
  pass, under 120 s, and only when a single pass stalls for tens of seconds.
- The console gate asks for grants again after a fresh item lookup, so a slow
  lookup cannot keep a removed role.

## Evidence

At `a1f12cb` plus the evidence commit, and again after the CodeQL fixes, temporary `HOME`, `authlib` 1.9:

- `PYTHONPATH=apps/backend pytest -q -n 6`: 2136 passed, 1 skipped.
- `ruff check` and `ruff format --check`: clean. `ratchet_lint.py --base
  origin/dev` (ruff and mypy): passed.
- `dump_api_contract.py --check`: up to date. `openapi-spec-validator`: OK.
- `apps/frontend-web`: `npm run typecheck` clean, `vitest` 333 passed (before the
  review fixes, which touch no frontend file).
- `factory verify run model-cfactory-card-lifecycle`: holds; recorded.
- At `2bda188` (tests only, after the second diff review): `pytest -q -n 6` 2137
  passed, 1 skipped; `ratchet_lint.py` (ruff and mypy), `dump_api_contract.py
  --check` and `openapi-spec-validator` passed. Swapping `visible_store_dep` for
  `store_dep` on rollups, worker progress or evidence media, one at a time, now
  fails one visibility test each. Model not re-run: no model input changed.
- Rollback rehearsal: branch bootstrap on a temp database `created`; with the
  partial revert `upgraded`; `test_schema_bootstrap.py` and both head-pin test
  files: 29 passed.
- After the third diff review (per-send expiry check): `pytest -q -n 6` 2137
  passed, 1 skipped, 1 failed
  (`test_notes_publication_runs_in_threadpool`, a two-second wait in a file this
  task does not touch; its file then passed 32/32 three times alone). `ruff
  check` and `ruff format --check` on the CI paths, `ratchet_lint.py`,
  `dump_api_contract.py --check` and `openapi-spec-validator` passed. Model not
  re-run: no model input changed.
- After the fourth diff review (re-judge after a slow send): `pytest -q -n 6`
  2139 passed, 1 skipped; `ruff check`, `ruff format --check`,
  `ratchet_lint.py` (ruff and mypy), `dump_api_contract.py --check` and
  `openapi-spec-validator` passed. With the re-judge or the failure-entry
  removal taken out, its test fails. Model not re-run: no model input changed.
- After the fifth diff review (decision timed from before filtering; no board
  read for a filtered socket): `pytest -q -n 6` 2141 passed, 1 skipped;
  `ruff check`, `ruff format --check`, `ratchet_lint.py` (ruff and mypy),
  `dump_api_contract.py --check` and `openapi-spec-validator` passed. Both new
  tests fail on the sources of `650b9ab`. Model not re-run: no model input changed.
- After the sixth diff review (second pass bounded at 60 s; grants asked again
  after the console's item lookup): `pytest -q -n 6` 2144 passed, 1 skipped;
  `ruff check`, `ruff format --check`, `ratchet_lint.py` (ruff and mypy),
  `dump_api_contract.py --check` and `openapi-spec-validator` passed. The 120 s
  case and the console lookup test failed before the fix; the 30 s case passed
  before and after. `test_a_role_removed_during_slow_filtering_is_honoured` now
  stalls its first pass only. One earlier `-n 6` run of the visibility and proxy
  files also failed `test_proxy_streams_pane_bytes_and_drops_control_frame`
  (no viewer, so no changed code runs); its file then passed 11/11 three times
  and it passed in the full run. Model not re-run: no model input changed.
- Not run: PostgreSQL, a browser against a real auth proxy.

## Review triage

- codex r1: 9 findings
- codex r1 F1 [blocker] a queued payload or a stale progress record could be authorized by a replacement row => fixed (b5ead360d2)
- codex r1 F2 [blocker] an untrusted event could use a trusted writer's id => fixed (b5ead360d2)
- codex r1 F3 [blocker] the unscoped store would judge another tenant's rows with the default tenant's grants => fixed (b5ead360d2)
- codex r1 F4 [blocker] the socket READ-key check was not stated as kept => fixed (b5ead360d2)
- codex r1 F5 [blocker] the local delete after execute was unconditional => fixed (b5ead360d2)
- codex r1 F6 the console decision cache would stack on the grants cache => fixed (b5ead360d2)
- codex r1 F7 import cycle through api_deps and eager repository reads => fixed (b5ead360d2)
- codex r1 F8 /api/refresh counts disclose hidden activity => fixed (b5ead360d2)
- codex r1 F9 the O5 check measured issue state, not isolation => fixed (b5ead360d2)
- codex r2: 7 findings
- codex r2 F1 [blocker] the delete version missed a new completion by a known writer => fixed (1c1ecfcc7c)
- codex r2 F2 [blocker] progress was published before its report, and was not bound to the row => fixed (1c1ecfcc7c)
- codex r2 F3 [blocker] a browser-key event sent before rollout became trusted data => fixed (1c1ecfcc7c)
- codex r2 F4 [blocker] membership and proposal could read different rows => fixed (1c1ecfcc7c)
- codex r2 F5 [blocker] a failing registry refresh kept old mappings => fixed (1c1ecfcc7c)
- codex r2 F6 [blocker] the rollback step destroyed the writer history => fixed (1c1ecfcc7c)
- codex r2 F7 a serialized event repo changed unrestricted payloads => fixed (1c1ecfcc7c)
- codex r3: 3 findings
- codex r3 F1 [blocker] a manually added repository row could keep its old project after a successful registry refresh => fixed (f07755a8ef)
- codex r3 F2 [blocker] bulk report changes could overwrite a concurrent writer => fixed (f07755a8ef)
- codex r3 F3 [blocker] pruning could delete a completion committed after its read => fixed (f07755a8ef)
- codex r4: 5 findings
- codex r4 F1 [blocker] the planned rollback would stop the old image at startup on an unknown revision => fixed (8a7ae3b9ce)
- codex r4 F2 [blocker] an old registry list could be paired with a newer freshness flag => fixed (8a7ae3b9ce)
- codex r4 F3 [blocker] the completion-survival test cannot hold for re-key pruning => fixed (8a7ae3b9ce)
- codex r4 F4 [blocker] two tests pin the old alembic head and were not listed => fixed (8a7ae3b9ce)
- codex r4 F5 the PostgreSQL lock boundary was not stated => fixed (8a7ae3b9ce)
- codex r5: 2 findings
- codex r5 F1 the partial revert dropped the column guard => fixed (f8ad27a56e)
- codex r5 F2 the re-key test did not fix the commit order => fixed (f8ad27a56e)

Codex r5 verdict: READY, no blocking finding (read-only, on a6692b7; its
two non-blocking notes are folded above).

- codex-diff r1: 4 findings
- codex-diff r1 F1 [blocker] a repository listed under two registry projects kept the linked one => fixed (a1f12cb)
- codex-diff r1 F2 [blocker] live agent content was judged by older reports only => fixed (a1f12cb)
- codex-diff r1 F3 [blocker] a console could deliver after token expiry when setup was slow => fixed (a1f12cb)
- codex-diff r1 F4 [blocker] tasks sharing a key could get the creation time of a replacement row => fixed (a1f12cb)

Codex diff review (read-only, model not reported, run `da140554`, on
`31f2ca2..d10bea4` plus the type fix): NOT READY for the four findings above, all
confirmed against the code and fixed with a test each. Codex could not run tests.
The fixes were not reviewed again by that run.

- codex-diff r2: 4 findings
- codex-diff r2 F1 the rollups, worker progress and evidence media filters had no test that fails without them => fixed (2bda188)
- codex-diff r2 F2 an open console sees a repository change only after a poll records it => accepted, no change: the approved re-check of recorded writers and project holds, and the live repository check is extra (D4 stricter, see Deviations)
- codex-diff r2 F3 process detail and evidence media are judged by recorded reports only => accepted, no change: the recorded-report design, see Deviations
- codex-diff r2 F4 `live_agents.py` was not in `files:` => fixed (added with this entry)

Codex r2 diff review verdict: NOT READY for F1, a test gap; it reported no
fail-open path on the recorded-report policy and no lost-data bug. F2 and F3
were judged not blocking. The F1 tests were not reviewed again.

- codex-diff r3: 3 findings
- codex-diff r3 F1 a viewer whose token expired during an earlier, slow send still got that batch => fixed (a per-send expiry check, with a test that failed without it)
- codex-diff r3 F2 the socket `Origin` check ignores port and scheme => accepted, no change: the approved hostname rule, not a regression; limit recorded in Deviations
- codex-diff r3 F3 `/api/progress` reads the store version once per record for a restricted caller => accepted, no change: efficiency only, a batched read is a follow-up

- codex-diff r4: 3 findings
- codex-diff r4 F1 one batch's grants decision could be used after a role was removed, for as long as an earlier send stalled => fixed (a viewer is judged again when more than a second has passed, with a test that failed without it)
- codex-diff r4 F2 the close-at-expiry timer starts only after the first snapshot send returns => accepted, no change: every send rechecks expiry, so no data goes out after it; a stalled send only delays the 1008 close
- codex-diff r4 F3 remembered grants failures were never removed => fixed (an entry is dropped once that identity's grants are read again)

- codex-diff r5: 4 findings
- codex-diff r5 F1 [blocker] a role removed while a batch was being filtered did not stop that batch, because the decision was timed from after filtering => fixed (timed from before it, with a test that failed without the change)
- codex-diff r5 F2 a filtered socket's first snapshot read and serialised the whole board only to discard it => fixed (no board read for a filtered socket, with a test that failed without the change)
- codex-diff r5 F3 the close-at-expiry timer also waits for a stalled snapshot query or grants lookup => accepted, no change: as r4 F2, nothing is sent after expiry
- codex-diff r5 F4 an identity that never returns after an outage keeps its failure entry => accepted, no change: one small entry each, and a later successful read removes it

Codex r5 diff review (read-only, on `650b9ab`) was NOT READY for F1 and F2.
Codex ran no tests; the fixes were not reviewed again by that run.

- codex-diff r6: 2 findings
- codex-diff r6 F1 [blocker] the second pass of a stale batch was sent after checking only token expiry, however long it took => fixed (a result slower than 60 s is dropped, with a test that failed without it)
- codex-diff r6 F2 [blocker] the console read grants before a slow item lookup and kept them => fixed (asked again after the lookup, with a test that failed without it)

Codex r6 diff review (read-only, on `4b401f9`) was NOT READY for F1 and F2.
Codex ran no tests; the fixes were not reviewed again by that run.

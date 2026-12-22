---
status: draft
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
  - apps/backend/cfactory/app.py
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/progress.py
  - apps/backend/cfactory/access.py
  - apps/backend/cfactory/api_deps.py
  - apps/backend/cfactory/routes_workitems.py
  - apps/backend/cfactory/routes_actions.py
  - apps/backend/cfactory/routes_copilot.py
  - apps/backend/cfactory/copilot/service.py
  - apps/backend/cfactory/ws.py
  - apps/backend/cfactory/routes_ws.py
  - apps/backend/cfactory/routes_live_agents.py
  - apps/backend/cfactory/live_agent_proxy.py
  - openapi.yaml
  - apps/frontend-web/src/api-contract.json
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
  ones it hydrates, and updates the progress hub after the store.** A task
  that lost the row to a newer one still sends progress under the key.
- **D4. The live-agents list needs the agent's own writer recorded too**, as
  the console does: the row carries that task's title.
- **D5. In grants mode a non-admin `execute` must equal a fresh proposal**
  (target, method, endpoint, payload, follow-ups). Today the endpoint in the
  request body is run with the service token, so checking the key alone would
  bound nothing.
- **D6. "Grants mode" is per tenant: OIDC issuer set, keystore not open, and
  `grants_binding(tenant)` present.** Elsewhere the new code is not entered,
  so no tenant-mode caller gets a new 401, 403 or 503.
- **D7. A path that matches connected rows with different or missing project
  ids has no project.**

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 `/api/ws` sends only visible projects' items and progress | `tests/test_visibility_sockets.py`: two members and an admin | pre-merge |
| O2 live agents list and console show only visible agents | `tests/test_visibility_sockets.py` and `tests/test_live_agent_proxy.py`: hidden equals unknown | pre-merge |
| O3 cockpit socket without identity refused, nothing sent without grants | `tests/test_visibility_sockets.py`: 1008 cases, failing grants | pre-merge |
| O4 tenant mode, org admins, key-only callers unchanged | full suite green, plus same-payload tests in `test_visibility_routes.py` | pre-merge |
| O5 no push reaches another tenant | #661 merged and closed; this PR keeps the limit for grants sockets (step 4 test) | post-merge |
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
   - `store.py`: helper `writer_id(service, task_id)` and
     `_record(row, writer, repo) -> bool`: `None` becomes `{"legacy": []}`
     (a newly constructed row starts at `{}`), add the writer, append a
     non-empty string repo, never remove. When only `repo_reports` changes,
     `flag_modified(row, "updated_at")` so `onupdate` does not restart the
     stall clock (#105).
   - `upsert_from_event` (476-536): new keyword `trusted: bool = True`; record
     `writer_id(...)` with `event.repo if trusted else None` before the
     heartbeat early return. A duplicate stays a no-op.
   - `upsert_snapshot` (538-634): `BEGIN IMMEDIATE` on SQLite and
     `for_update=True` as `upsert_from_event` does; record `state.repo` before
     the `unchanged` / `superseded` early return.
   - `store.py`: `record_writers(items)` - one locked transaction per item,
     existing rows only; `reports(keys) -> {key: repo_reports}`;
     `restricted(predicate)` - a copied view whose `get()` (732) and `list()`
     (737) drop rows where `predicate(row.repo_reports)` is false. `reports()`
     applies it too. Writes are not filtered.
   - New `visibility.py`: `repo_table(cards, settings)` (when
     `settings.registry_binding(cards.tenant)`, call `registry_projects(...,
     reconcile=cards.apply_registry)` first, as `projects.list_projects`
     does; then `cards.repositories()` joined to `cards.connections()` for the
     provider), `project_of(reports, table)` and `restrict(store, access,
     table)` (returns `store` itself for tenant mode and org admins).
   -> verify by `tests/test_visibility.py`: no writers; `None`; `legacy`; one
   writer without a repo; unmatched; two projects; same path on two rows with
   different or no project; provider prefix match and mismatch; a URL-shaped
   value; a no-op poll records a writer and leaves `updated_at`; two
   concurrent writers both survive; `_ensure` guard on a pre-change SQLite
   table. `alembic upgrade head` and `downgrade -1` on a temp database.
   Deps: none. Traps: `created_at`/`updated_at` read back naive; the deployed
   store has no alembic step, so the guard is what runs in production.
   Skills: none.

2. **Report sources and trust.**
   - `models.py` `CompletionEvent` (216-): add `repo: str | None = None` and a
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
     pass `trusted=` from `request.state` to `upsert_from_event`.
   - `access.py`: `grants_on(settings, keystore, tenant)` (D6).
   - `progress.py` `poll_progress_once` (136-190): call
     `store.record_writers(items)` after `hydrate`, for all `items`; collect
     the adapter's progress records and `hub.update` them after that (the
     `store is None` path keeps updating).
   - `openapi.yaml` `CompletionEvent`: add nullable `repo`. Run
     `PYTHONPATH=apps/backend python scripts/dump_api_contract.py`.
   -> verify by `tests/test_visibility.py`: both event shapes and both at
   once; warn-mode event records no repo; cockpit key 403 in grants mode and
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
   - `api_deps.py`: `visible_access_dep` returns `TENANT_ACCESS` unless
     `grants_on`, else what `card_access_dep` returns; `visible_store_dep` =
     `restrict(store_dep, access, repo_table(cards_store_dep, settings))`.
   - `routes_workitems.py` (34-232): every `Depends(store_dep)` becomes
     `visible_store_dep` (list, search, needs-you, rollups, tokens, by-worker,
     worker progress, cost routing, anomalies, evidence, timeline, process,
     get). `/api/progress` (135) keeps only records whose key is in
     `store.reports(keys)` for non-admin grants callers.
   - `routes_actions.py`: `propose` (122) and activity (293) use
     `visible_store_dep`. `execute` (149): first thing, for grants non-admins -
     404 when the restricted store has no item; `require_project(project,
     "member")`; `propose(store, kind, key, note=payload.get("feedback") or
     payload.get("reason"))` must equal the request on `target_service`,
     `method`, `endpoint`, `payload` and `follow_ups`, else 403 (D5). This runs
     before `_pause_refusal`. `audit` (231) and `audit_chain` (274): org admin
     when `grants_on` (via `visible_access_dep`).
   - `routes_copilot.py` (28) takes `visible_store_dep` and
     `copilot/service.py` `Copilot.ask(question, store=None)` uses it instead
     of the global store.
   -> verify by `tests/test_visibility_routes.py`: one test per route above
   (hidden item omitted or the same status and body as unknown); member,
   viewer, admin, key-only and tenant mode; `execute` with another task's
   endpoint under a visible key is 403 and sends nothing upstream; grants down
   is 503 with no data.
   Deps: 1, 2. Traps: the `{correlation_key:path}` catch-all stays last
   (#603); `copilot` tests override `copilot_dep` with their own store.
   Skills: none.

4. **Live feed.**
   - `config.py` / `app.py` (150-154): move the CORS origin list into one
     function both use.
   - `visibility.py`: `Viewer(identity, store, cards, settings, transport)`;
     `authorize_socket(websocket, ...) -> (rejected, viewer | None)` (tenant
     from `X-Tenant-Id` through `resolve_tenant`; not `grants_on`: no viewer;
     401 from `identify` or a bad `Origin`: close 1008; key-only: no viewer);
     `filter_for(viewers, message)` - snapshot items, `workitem` and
     `progress` by `correlation_key` against the restricted store's
     `reports()`, any other type dropped; access per `(tenant, email)` once
     with `asyncio.gather` over `run_in_threadpool`, table once per tenant,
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
   and missing `Origin` 1008; a progress record with no row; a grants viewer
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
     `allowed(spec_id)` (access, visibility and writer, cached 5 s, any error
     false) and the expiry to `proxy_agent_console`.
   - `live_agent_proxy.py` (113-157): after `resolve_spec_id`, not allowed
     closes 4404 `no live agent for key` before connecting upstream; the pump
     asks `allowed` before each frame and closes the same way; `_bridge` stops
     at token expiry with 1008. No viewer: unchanged.
   -> verify by `tests/test_live_agent_proxy.py` and
   `tests/test_visibility_sockets.py`: hidden and unknown give the same code
   and reason and upstream is never dialled; visible item but unrecorded
   spec_id; access removed mid-stream stops frames within 5 s (fake clock);
   expiry closes.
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
   `--check`.
   Deps: 1-5. Traps: history is append-only. Skills: none.

## Post-merge

1. #661 closed; then tick O5 on the issue.
2. Grants mode is not enabled by this PR. Before anyone enables it: PF#1224,
   TF#1828 and AIF#2364 done; the two cluster checks in step 6; an owner
   decision (access setting).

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

Revert the merge commit. The nullable column can stay: old code ignores it
(`alembic downgrade -1` drops it if wanted). Grants mode must be off before
rolling back, because old code has no work-item filter. Before turning grants
on again after a rollback or a period with mixed replicas, run
`UPDATE work_items SET repo_reports = NULL` so rows that old code wrote to are
admin-only again instead of trusting an incomplete writer list.

## Deviations

None yet.

## Evidence

None yet: nothing is implemented.

## Review triage

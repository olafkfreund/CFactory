---
status: approved
issue: 709
spec: spec/2026-12-23-709-unbound-socket-default-tenant.md
tiers:
  1: "heavy - security: a tenant boundary"
  2: "light - one guide section"
reviewers:
  - agy (plan)   # second provider checks what the other tenants lose
  - agy (diff)   # independent check of the boundary and the caught error
files:
  - apps/backend/cfactory/upstream_ws.py
  - tests/test_upstream_ws_tenant.py
  - tests/test_tenant_live.py
  - tests/test_card_stage_actions.py
  - tests/test_card_tenant_writes.py
  - docs/guides/multi-tenant.md
  - intent/2026-12-23-709-unbound-socket-default-tenant.md
  - spec/2026-12-23-709-unbound-socket-default-tenant.md
  - plan/2026-12-23-709-unbound-socket-default-tenant.md
dependencies: []
---

# Plan: an event socket without an org is the default tenant's

CFactory, branch off `dev`. The PR says `Closes #709` and repeats "What a
deployment with several tenants loses".

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Approved design

- With multi-tenancy on, `handle_message` treats a socket without an org binding
  as bound to `default`. With it off, `tenant` stays `None`.
- A scoped upsert that raises `IntegrityError` (another tenant owns the key) is
  logged and dropped whole, cards included. The function returns the event. This
  applies to bound sockets too.
- `routes_events.py` is not touched. `card_intake.py` is not touched: the
  scoping line in `_plan_holders` is redundant for production callers but still
  reachable by a direct `apply_status` call, and the file is covered by
  `verify/` (`model-cfactory-card-lifecycle`). No covered file changes.
- The rules of #517, #661, #696, #700, #702, #704 and #706 stay.

## What a deployment with several tenants loses

The socket with a factory's primary key, or a bare `..._ORG_TOKENS` entry, stops
reaching tenants other than `default`: no work item updates, live pushes or card
stages from it. `CFACTORY_<SERVICE>_ORG_TOKENS=tenant=key` gives a tenant its own
socket (a key equal to the primary is ignored).

That socket works only if the primary key does not hear the tenant: the primary
must be a key the upstream binds to the `default` tenant's org. With a
service-wide primary, the two sockets race on a new key. If the primary wins, the
work item is `default`'s, b's socket drops the key from then on, and b's card is
settled by neither. Today that order still settles b's card, so this is a real
loss for such a setup. The full fix is a `(tenant_id, correlation_key)` key (a
migration, follow-up).

Upgrade step: work items already stored under `default` for another tenant must
be moved with `scripts/retenant_work_items.py --tenant <t> --keys-file keys.txt`,
before or right after adding its binding. Until then the socket does not update
those keys' cards.

Without a binding it has
`POST /api/events` with `X-Tenant-Id`, `POST /api/refresh` and the progress poll.
A `default` card on a key whose work item another tenant owns is also no longer
settled by the socket.

## Done when

`T` below is `tests/test_upstream_ws_tenant.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 The unbound socket reaches `default` only | `T`: `test_no_org_binding_settles_the_default_card_only`, `test_no_org_binding_leaves_another_tenants_card_and_work_item`; `test_unbound_upstream_push`, `test_unbound_push_reaches_the_default_tenant` | pre-merge |
| O2 A bound socket reaches its tenant | `T`: `test_an_org_bound_socket_still_reaches_its_tenant` | pre-merge |
| O3 Another tenant's key is dropped, not raised | `T`: the same test, second half | pre-merge |
| O4 Multi-tenancy off is unchanged | `T`: `test_multi_tenant_off_is_unscoped`, `test_multi_tenant_off_still_raises_an_integrity_error` | pre-merge |
| O5 The guide says what is lost, which key the primary must be, and how to move old rows | `docs/guides/multi-tenant.md` | pre-merge |
| Known limit is on record | `T`: `test_an_unbound_socket_that_reads_a_new_key_first_owns_it` | pre-merge |

The whole of `tests/` passes, except
`test_run_refuses_cfactory_from_outside_the_snapshot`, which needs
`PYTHONPATH` to name the checkout and fails here without it.

## Steps

1. Scope the unbound socket. Tests first.
   - New `tests/test_upstream_ws_tenant.py`, the tests above: two tenants'
     `FCT-1` on one key, events through `handle_message`. The fixture sets
     `CFACTORY_MULTI_TENANT` and calls `config.reset_settings()`. Do not patch
     `config.get_settings`. Four fail before the fix, the two multi-off ones pass.
     The org-bound test also asserts the warning.
   - `apps/backend/cfactory/upstream_ws.py`, `handle_message` (line 117):
     - line 131: `tenant = (tenant or DEFAULT_TENANT) if get_settings().multi_tenant else None`;
     - line 135: wrap the upsert in `try`; on `IntegrityError` re-raise when
       `not tenant`, else `log.warning` with `sanitize_log(event.correlation_key)`,
       "belongs to another tenant", and `return event`;
     - import `IntegrityError` (`sqlalchemy.exc`), `sanitize_log`
       (`factory_common.logsafe`) and `DEFAULT_TENANT` (`.config`);
     - update the docstring and the two comments that say the store is unscoped.
   - `tests/test_tenant_live.py`, `test_unbound_upstream_push`: with
     multi-tenancy on, b gets nothing for `kb`.
   - `tests/test_card_stage_actions.py`,
     `test_an_upstream_advance_is_audited_for_the_cards_tenant`: the unbound case
     uses a `default` card.
   - `tests/test_card_tenant_writes.py`, `socket` fixture: docstring only.
     `_configured` patches `config.get_settings`, so these tests run with
     multi-tenancy read as off. They test `apply_status`
     with an unscoped store, not a real socket; say so.
2. `docs/guides/multi-tenant.md`, "Cards and events with no tenant": the unbound
   socket is `default`'s, what is dropped, how to bind a tenant, which key the
   primary must be, and the `retenant_work_items.py` step. The root
   `guides/multi-tenant.md` does not describe sockets. The repo has no
   changelog; no API or OpenAPI change.


## Tests

Run `tests/` in four parts with `-o pythonpath=apps/backend`, under a temporary
`HOME`.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

## Evidence

- 1 red: `pytest tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` with the code of dev → 5 failed, 27 passed
- 1: 721a2d8
- 1: `pytest` over the whole of tests/ in four parts → 2631 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev on this machine too)
- 1: `python scripts/ratchet_lint.py --base origin/dev`, for ruff and mypy → no new violations
- 2: docs/guides/multi-tenant.md
- O1: `pytest tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` → 32 passed
- O2: `pytest tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` → 32 passed
- O3: `pytest tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` → 32 passed
- O4: `pytest tests/test_upstream_ws_tenant.py tests/test_tenant_live.py` → 32 passed
- O5: docs/guides/multi-tenant.md

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 the note on the socket fixture names the wrong caller => fixed (ee07b7c)
- agy-plan r1 F2 no test that a default client still gets its push => fixed (ee07b7c)
- agy-plan r1 F3 how the multi-off test raises the error is not said => rejected: the test itself shows it, it replaces the store's upsert
- agy-plan r1 F4 two line numbers are off by one => rejected: the text of each line is named too
- agy-diff r1: 3 findings
- agy-diff r1 F1 the guide says too much about the refresh route and leaves out the poll => fixed (docs/guides/multi-tenant.md)
- agy-diff r1 F2 two tests rely on the environment for multi-tenancy off => fixed (tests/test_upstream_ws_tenant.py)
- agy-diff r1 F3 a test runs the same case twice => fixed (tests/test_tenant_live.py)

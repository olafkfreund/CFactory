---
status: approved
issue: 684
spec: spec/2026-12-23-684-card-tenant-writes.md
tiers:
  1: "heavy - tenant isolation of card writes, event ownership and the issue poll"
  2: "light - re-record the card model evidence that card_intake.py makes stale, with its existing gate"
  3: "light - one guide section"
reviewers:
  - agy (plan) # default plan review; step 1 is heavy
  - agy (diff) # a provider other than the implementer
files:
  - intent/2026-12-23-684-card-tenant-writes.md
  - spec/2026-12-23-684-card-tenant-writes.md
  - plan/2026-12-23-684-card-tenant-writes.md
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/card_scope.py
  - apps/backend/cfactory/issue_import.py
  - tests/test_card_tenant_writes.py
  - docs/guides/multi-tenant.md
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: a write for a card stays in that card's tenant (CFactory#684)

Card keys are numbered per tenant, so two tenants can both have `FCT-1`. The
upstream socket with no org binding and the issue poll hold an unscoped card
store. `CardStore.get`, `update` and `update_stage_runs` then match `card_key`
alone and hit the first tenant's row.

This work goes on top of CF#679 (merged as 332366e; tried on its HEAD 8a69f44),
which merges first. Line numbers are at that commit. #679 already puts the
card's tenant on the audit entry in `_advance`; keep it. Rebase this branch onto
dev after #679 has merged.

A tried diff of steps 1 and 3 exists outside the repo (`cf684.patch`, relative to
8a69f44, test in `cf684-tests/`). This plan is complete without it.

## Approved design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Scope the store once, where the card has been found. No new tenant arguments.
- Name a card by `(tenant_id, card_key)` when claimants are compared.
- An event also finds its card by the run's own ids (`upstream_id`, `listed_id`),
  because `ref` can be the shared correlation key.
- An event with no tenant that cannot be tied to one tenant's card writes
  nothing. The existing warning `no card settled for shared correlation key` is
  the record.
- The issue poll is the `default` tenant's: scope its store to `store.tenant`,
  not to the card it finds.
- Multi-tenant off: unchanged, since every row is `default`.

Already right, do not change: `apply_polled` (`cards.scoped(card.tenant_id)`
since #673), `card_ops._deliver_issue_state`, REST and MCP request stores,
investigation leases, stop and recover (request paths only). There is no start-up
recovery of card stages.

## Done when

`T` below is `tests/test_card_tenant_writes.py`.

| Outcome | Proven by | When |
|---|---|---|
| O1 Only the sending tenant's card is written and advanced | `T`: `test_an_event_settles_only_the_card_that_sent_it`, `test_an_event_finds_its_card_by_the_runs_own_id`, `test_the_next_stage_is_sent_from_the_cards_tenant`, `test_another_tenants_events_settle_nothing`, `test_a_polled_result_settles_only_the_card_that_sent_it` | pre-merge |
| O2 No guess | `T`: `test_an_event_both_tenants_sent_is_not_guessed` | pre-merge |
| O3 The issue poll stays in `default` | `T`: `test_the_issue_poll_writes_only_its_own_tenants_cards` | pre-merge |
| O4 Flag off unchanged | existing `tests/test_card_stage_actions.py`, `tests/test_card_poll_settle.py`, `tests/test_issue_poll.py`, `tests/test_correlation_key_scope.py` | pre-merge |

## Steps

1. Add `tests/test_card_tenant_writes.py`, see it fail, then make the code changes
   in `apps/backend/cfactory/`.

   `card_scope.py`, first line of `effective_repository_id` (28), before
   `project = ...`:

   ```python
   cards = cards.scoped(card.tenant_id)  # #684: never another tenant's repository
   ```

   `card_scope.py`, new function before `matches_event` (50):

   ```python
   def card_id(card: Card) -> tuple[str, str]:
       """What names one card: card keys repeat across tenants (#684)."""
       return card.tenant_id, card.card_key
   ```

   `card_scope.py`, `matches` in `matches_event`: instead of `ref` alone,
   `any(attempt.get(k) in refs for k in ("ref", "upstream_id", "listed_id"))`.

   `card_scope.py`, `other_claimants` (99): the filter becomes
   `if card_id(other) != card_id(card)`.

   `card_intake.py`, `_card_for_event` (from 1673):

   ```python
   seen = set(map(card_scope.card_id, every))
   every += [c for c in live if card_scope.card_id(c) not in seen]
   repos = {card_scope.card_id(c): card_scope.effective_repository_id(cards, c) for c in every}
   ...
           mine = card_scope.card_id(card)
           others = [(o, repos[i]) for o in every if (i := card_scope.card_id(o)) != mine]
           if card_scope.owns_event(card, event, others, repos[mine]):
   ```

   `card_intake.py`, `apply_status` (1715):

   ```python
   item = card_scope.scoped_item(cards, card, item)[0]  # unscoped: every claimant
   # #684: card keys repeat across tenants. Every read and write below is the card's tenant's.
   cards = cards.scoped(card.tenant_id)
   ```

   `issue_import.py`, first line of `poll_once` after the docstring (752):

   ```python
   store = store.scoped(store.tenant)  # #684: the poll loop hands in an unscoped store
   ```

   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_tenant_writes.py tests/test_card_stage_actions.py tests/test_card_poll_settle.py tests/test_issue_poll.py tests/test_correlation_key_scope.py`;
   `ruff check` and `ruff format --check` on the three changed modules and the new
   test; and, in `apps/backend`,
   `mypy --strict cfactory/card_intake.py cfactory/card_scope.py cfactory/issue_import.py`
   before and after: the same errors, ignoring line numbers
   Deps: none
   Traps: scope `cards` after `scoped_item`, not before, or another tenant's
   events settle this card. `apply_polled`'s test passes on the old code too: it
   guards behaviour #673 already fixed. The issue poll test takes its fixtures
   from `tests/test_issue_poll.py`. The `no card settled` assert is what
   guards the `(tenant_id, card_key)` filter in `_card_for_event`: the card state
   alone does not, since `scoped_item` hides a wrong pick. The `seen` set there
   only matters in a re-key race and has no test.
   Skills: none
2. After the code commit run `factory verify run model-cfactory-card-lifecycle`
   and commit `verify/ledger.tsv` and `verify/history.tsv`: the ledger covers
   `card_intake.py`.
   → verify by `python -m pytest -o "pythonpath=apps/backend tests" -q tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: three gate tests there fail until this is done.
   `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on plain dev.
   Skills: none
3. `docs/guides/multi-tenant.md`: new section before `## X-Tenant-Id resolution`:

   ```markdown
   ## Cards and events with no tenant

   Card keys are numbered per tenant, so two tenants can both have `FCT-1`. The
   upstream socket with no org binding and the progress poll carry no tenant. Once
   they have found a card, they read and write it as that card's tenant only.

   If cards in more than one tenant claim one correlation key, an event settles a
   card only when exactly one of them sent that run. Otherwise no card changes and
   the backend logs `no card settled for shared correlation key`.

   The background issue poll is the `default` tenant's: it reads and writes only
   that tenant's cards.
   An issue that only another tenant's card tracks is no longer synced by this poll.
   If a repository of `default` holds that issue, it can appear as a new card in
   `default`.

   ```

   There is no changelog, and no API or OpenAPI change.
   → verify by reading the section against step 1
   Deps: 1
   Skills: none

## Tests

`tests/test_card_tenant_writes.py`, two tenants that each hold `FCT-1` on one
key: seven functions, nine cases. The polled guard passes on the old code too, as
`apply_polled` is already scoped; the others fail there. Full suite with the change and without the evidence of
step 2: only the four tests of `tests/test_card_lifecycle_model.py` named in step
2 fail.

## Rollback

Revert the commit. No data or schema changes.

## Deviations

## Evidence

- 1 red: `pytest tests/test_card_tenant_writes.py` on origin/dev 332366e without the change → 8 failed, 1 passed (the polled guard, already scoped)
- 1: `pytest tests/test_card_tenant_writes.py tests/test_correlation_key_scope.py tests/test_card_poll_settle.py tests/test_orphaned_dispatch.py` → 104 passed
- 1: `ruff check apps/backend/cfactory; ruff format --check; scripts/ratchet_lint.py (ruff and mypy)` → clean, no new violations
- 1: `pytest tests/test_*.py` in four parts → 2418 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on this machine without the change too)
- 2: `factory verify run model-cfactory-card-lifecycle` → holds
- 2: ceb08eb
- 3: docs/guides/multi-tenant.md
- O1: `pytest tests/test_card_tenant_writes.py` → 9 passed
- O2: `pytest tests/test_card_tenant_writes.py -k not_guessed` → 1 passed
- O3: `pytest tests/test_card_tenant_writes.py -k issue_poll` → 1 passed
- O4: `pytest tests/test_card_stage_actions.py tests/test_card_poll_settle.py tests/test_issue_poll.py tests/test_correlation_key_scope.py` → all passed within the full run above

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 An event is dropped although the run's own id ties it to one card => fixed (c4971e19f5)
- agy-plan r1 F2 The poll drops a result when two tenants have the same TFactory id in different projects => rejected: a missing result that was there before, not a write to the wrong card; named in the spec
- agy-plan r1 F3 The number of tests in Tests and Done when differs => fixed (c4971e19f5)
- agy-diff r1: 2 findings
- agy-diff r1 F1 The Evidence section is empty => fixed (plan/2026-12-23-684-card-tenant-writes.md)
- agy-diff r1 F2 The model evidence note says the import is scoped to the found card's tenant, it is scoped to the poll's own => rejected: the history file is append-only; the spec and the guide state it correctly

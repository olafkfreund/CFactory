---
status: draft
issue: 704
tiers:
  1: "standard — new matching logic in one path, with a red regression test"
  2: "light — one guide section"
  3: "light — refresh the model ledger with the existing tool"
reviewers:
  - agy (plan)   # second provider checks the matching rule and the tenant scope
  - agy (diff)   # independent check of the card write and its guards
files:
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/cards.py
  - tests/test_card_pfactory_event.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
  - plan/2026-12-23-704-pfactory-event-settles-plan.md
dependencies: []
---

# Plan: a PFactory event settles the plan stage of its own card (#704)

## Why

A card's `plan` stage is settled only by the progress poll, at least 10 minutes
late, and only with `CFACTORY_LIVE_PROGRESS` on. PFactory's event is ignored.

Run on PFactory `origin/dev`: `ingest_text` answers `session_id: 001-health`
with `correlation_key: null`, so CFactory joins a new card on `001-health`. The
events of those sessions carry:

| status | `correlation_key` | `task_id` |
|---|---|---|
| rejected | `pf-001-health` | `001-health` |
| discarded | `pf-002-health` | `002-health` |
| emitted, with a repo | `o/r#7` | `003-health` |

None has an `id` or a `project_id`. `_card_for_event`
(`card_intake.py`) looks cards up by `correlation_key` only, so it finds none.
A second plan, or a card joined on an issue, never matches either.

PFactory does not ignore a key CFactory sends: CFactory sends none, and
`IngestTextBody` refuses unknown fields. No PFactory change is needed.

## Proposed outcome

- **O1.** The event of a card's current plan session settles the `plan` stage,
  and a run continues.
- **O2.** Events of an earlier or unknown session, worker heartbeats and
  non-final statuses settle nothing.
- **O3.** An event never settles another tenant's card.
- **O4.** An event and the poll give one result and one next dispatch.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `CardStore.list_by_plan_session(session_id)`: cards in the store's tenant
  whose `stage_runs.plan.upstream_id` (or `listed_id`, for attempts older than
  #700) is the session, soft-deleted cards included, as the poll counts claims.
  The database filters; no card is loaded to be skipped.
- `_settle_by_session`, called by `apply_status` before the key lookup: only
  for `service: pfactory`, never for `worker` / `worker_progress`, and only for
  a done, failed or stuck status (no lookup for progress events). It acts only
  when exactly one card holds the session and that card is not joined on the
  event's key (that case keeps today's path). A deleted card claims but is
  never written.
- It settles the way the poll does: a view holding only the event's plan slice,
  `_settle(..., polled=True)` so the card status comes from the stage records,
  then `_advance` and `_write_polled_status`, only if `plan` was settled.
- Tenant: `/api/events` and an org-bound relay socket pass a scoped store. The
  relay socket without a binding passes an unscoped one, so with multi-tenancy
  on `_settle_by_session` scopes it (`cards.scoped(cards.tenant)`, i.e.
  `default`) before the lookup.
- History is not searched: an earlier session is not the current attempt.
- `_settle` keeps its rules (#696, #700): `discarded` ends a `stopping` plan,
  a stopped or settled stage is not written again, so event then poll, or poll
  then event, is one result.
- `_card_for_event`, `_stale`, `_reported_since` and the stop, mark and re-send
  code are unchanged.

Rejected:

- Look up by `correlation_key == task_id`. Indexed, but it misses every second
  plan and every issue card.
- A correlation field on PFactory's ingest. Two repos, and `task_id` already
  names the attempt.
- A session table or index. The card table is small.

Risks and limits:

- A multi-tenant deployment: an event settles cards of its own tenant only
  (`X-Tenant-Id`, or the relay socket's org binding, else `default`). PFactory
  sends no header, so other tenants without a bound socket wait for the poll.
- The existing key path of `apply_status` still searches every tenant on the
  unbound relay socket. It predates this change and is not altered here; it
  needs its own issue.
- Session ids are `NNN-slug` from a counter. If PFactory loses its store, an id
  can repeat; two cards holding one id then settle nothing by event.
- The `pf-<session>` work item still appears beside the card's own item, as
  today.

Model (`scripts/models/cfactory-card-lifecycle.json`): no new state or
transition. This delivers the model's `event` action for `plan`
(`dispatched` -> `done` / `failed`), then `dispatch` of the queued `code` stage,
which the `settles` progress property assumes arrive. The descriptor does not
change.

## Done when

| Outcome | Proven by (tests/test_card_pfactory_event.py) | When |
|---|---|---|
| O1 The current session's event settles the stage | test_the_plans_own_event_settles_and_advances, test_an_ended_plan_without_a_build_blocks_the_card, test_a_discard_event_ends_a_stopping_plan | pre-merge |
| O2 Other events settle nothing | test_an_earlier_sessions_event_settles_nothing, test_other_events_settle_nothing, test_a_session_two_cards_claim_settles_neither, test_another_services_event_settles_nothing, test_a_deleted_claimant_still_claims_the_session, test_a_card_joined_on_the_events_key_is_left_to_the_key_path | pre-merge |
| O3 Another tenant's card is untouched | test_an_event_never_settles_another_tenants_card, test_the_relay_socket_never_settles_another_tenants_card | pre-merge |
| O1 An attempt older than #700 | test_an_attempt_that_holds_only_the_listed_id_settles | pre-merge |
| O4 One result for event and poll | test_an_event_and_the_poll_give_one_result | pre-merge |

## Steps

1. Add `tests/test_card_pfactory_event.py` and see it fail. Its events have the
   shape in the table above: no `id`. It also has
   `test_an_event_and_the_poll_give_one_result`, both orders: a plan settled by
   `_send` then `card_ops.settle_polled` over a `PFactoryAdapter` listing, and
   the reverse, each giving one `code` dispatch (set `_POLL_GRACE` to 0 as
   `tests/test_card_poll_settle.py` does). Then:
   - `cards.py`, beside `list_by_correlation_key` (near line 932, before
     `def list` for mypy): add `list_by_plan_session`, using
     `self._select(include_deleted=True).where(or_(plan["upstream_id"].as_string() == sid,
     plan["listed_id"].as_string() == sid))` with
     `plan = CardRow.stage_runs["plan"]`. `or_` is already imported.
   - `card_intake.py`, before `apply_status` (near line 2093): add
     `_settle_by_session(cards, key, event, *, settings, transport,
     on_dispatch)` as under Design, and call it in `apply_status` when `event`
     is not None, before `_card_for_event`.
   -> verify by the commands under Tests.
   Deps: none
   Traps: #702 edits the stop, mark and re-send code of `card_intake.py` at the
   same time; touch only the two places named. Card keys repeat across tenants:
   write through `cards.scoped(card.tenant_id)`.
   Skills: none
2. `docs/guides/planning-board.md`, before "When the completion event is lost":
   add "How a PFactory event finds its card" (match on `task_id`, what settles
   nothing, the multi-tenant limit). No OpenAPI change: the API does not change.
   The repo keeps no changelog.
   -> verify by reading it.
   Deps: 1
   Traps: none
   Skills: none
3. Commit steps 1 and 2, then `factory verify run
   model-cfactory-card-lifecycle --note '#704: PFactory event matched by session'`
   and commit `verify/ledger.tsv` and `verify/history.tsv` (guide, "Running it").
   The ledger covers `card_intake.py` and `cards.py`, so the gate is stale until
   then. If #702 merges first, rebase and run it again.
   -> verify by `tests/test_card_lifecycle_model.py`.
   Deps: 1, 2
   Traps: never edit the ledger by hand; history is append-only.
   Skills: none

## Post-merge

None.

## Tests

From `apps/backend`, with the test venv and a temporary `HOME`, no xdist:

- `python -m pytest ../../tests/test_card_pfactory_event.py` passes.
- CI's "ruff + mypy ratchet" job: `ruff check` and `ruff format --check` on the
  changed files pass, and `mypy --strict` on `card_intake.py` and `cards.py`
  reports no more errors than on `dev` (37 each in the trial).
- The whole suite in 4 parts (`ls ../../tests/test_*.py | awk "NR%4==N"`).
  Before step 3 the three `test_gate_*` tests of
  `test_card_lifecycle_model.py` fail with "stale".
  `test_run_refuses_cfactory_from_outside_the_snapshot` also fails on unchanged
  `dev` with this venv.

## Rollback

Revert the commits. No data or schema change.

## Deviations

None yet.

## Evidence

## Review triage

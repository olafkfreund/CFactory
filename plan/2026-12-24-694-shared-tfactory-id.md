---
status: approved
issue: 694
spec: spec/2026-12-24-694-shared-tfactory-id.md
tiers:
  1: "heavy - security: changes which card, in which tenant, may receive a polled verdict"
  2: "light - one paragraph in one guide"
  3: "light - re-record the card model evidence that card_intake.py makes stale, with its existing gate"
reviewers:
  - agy (plan) # default plan review
  - agy (diff) # a provider other than the implementer
files:
  - intent/2026-12-24-694-shared-tfactory-id.md
  - spec/2026-12-24-694-shared-tfactory-id.md
  - plan/2026-12-24-694-shared-tfactory-id.md
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/adapters/base.py
  - apps/backend/cfactory/adapters/tfactory.py
  - tests/test_card_poll_shared_id.py
  - tests/test_card_poll_settle.py
  - docs/guides/planning-board.md
  - verify/ledger.tsv
  - verify/history.tsv
dependencies: []
---

# Plan: match a polled TFactory result by its project (CFactory#694)

TFactory task ids repeat across projects. `apply_polled` (card_intake.py:1880)
requires one row per id before it checks the project, so a shared id drops the
result. Confirmed at a89fbbd. The adapter's blanking of `project_id` and the
project-blind claims count drop it too.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- Match rows on a new `AdapterItem.listed_project`, which is never blanked.
  `project_id` keeps the #672 blanking.
- Filter by the entry's `upstream_project`, then require exactly one row. No
  recorded project: skip.
- TFactory claims are per (id, project). A claim with no project counts for all.
  Claimants are (tenant, card key, stage). Dispatched `history` attempts claim
  too.
- A test stage never sent (queued or stopped, no `claimed_at`, no
  `dispatched_at`) claims nothing, unless an earlier attempt was claimed or
  failed without `dispatched_at`. Default keys (`FCT-n` per tenant) collide, so
  a waiting card would otherwise block every project.
- The claimants of a row are the union of the cards that claim its project and
  the cards whose claim names no project, not the sum of the two counts.
- A failed or unrecorded send that moved to `history` claims nothing. Accepted: see the spec's
  Risks.
- When ownership is unclear, keep skipping. Other services are unchanged.
- No changelog (the repo has none) and no OpenAPI change (`AdapterItem` is not
  in it).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 a card takes the result of its own project | test_another_projects_same_id_does_not_drop_the_result | pre-merge |
| O2 two cards, two projects, each its own result | test_two_tenants_with_one_id_in_two_projects_each_get_their_own | pre-merge |
| O3 unclear ownership is skipped | test_a_row_two_cards_could_own_settles_neither, test_a_card_with_no_row_of_its_own_project_waits, test_an_earlier_attempt_elsewhere_still_claims_its_project, test_a_queued_test_that_may_have_been_sent_still_blocks | pre-merge |
| O4 a card that sent nothing blocks nobody | test_a_card_that_never_sent_its_test_does_not_block, test_a_refused_earlier_send_claims_nothing, test_a_cards_own_earlier_attempts_do_not_block_it | pre-merge |

## Steps

1. Add `tests/test_card_poll_shared_id.py` and see it fail (8 failed, 6
   passed). It uses the fixtures of `test_card_poll_settle.py` and
   `test_card_stage_actions.py`, and covers the test names in "Done when", and one more:
   `test_an_ambiguous_listing_names_no_project_in_the_work_item` (#672 stays).
   The guard cases pass on the old code. Then:
   - `adapters/base.py:47`: add `listed_project: str | None = None` to
     `AdapterItem`. Do not add it to `to_state`.
   - `adapters/tfactory.py:129` (`_normalize`): set `project_id` and
     `listed_project` to the same checked string. Leave `list_items` alone.
   - `card_intake.py`: add `_never_sent(attempt)` and `_claims(rows)` above
     `_held` (line 1846). `_claims` drops a TFactory current entry that is
     `_never_sent`, when every history attempt is dispatched or `_never_sent`.
     In
     `apply_polled` (line 1901) use it instead of the `Counter`, filter `found`
     by `listed_project` for TFactory before `len(found) != 1`, and skip when
     the project's claimants plus the no-project claimants are more than one.
     Drop the unused `Counter` import.
   - `tests/test_card_poll_settle.py:889`: the hand-built item sets
     `listed_project`, not `project_id`.
   → verify by `python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_card_poll_shared_id.py tests/test_card_poll_settle.py tests/test_card_tenant_writes.py tests/test_adapters.py`
   Deps: none
   Traps: `-o "pythonpath=apps/backend tests"` is needed; never weaken the
   existing "settles neither" tests.
   Skills: none
2. `docs/guides/planning-board.md`, "When the completion event is lost" (line
   1079): say that two projects may use one id and each card takes its own, and
   that an unclear owner is left to the event.
   → verify by reading the paragraph against step 1
   Deps: 1
   Traps: none
   Skills: none
3. Manager, after the code commit: run `factory verify run
   model-cfactory-card-lifecycle` and commit `verify/ledger.tsv` and
   `verify/history.tsv`. The ledger covers `card_intake.py`. The model has no
   rule about polled matching, so the model files do not change.
   → verify by `python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_card_lifecycle_model.py`
   Deps: 1
   Traps: three gate tests there fail as stale until this is done.
   `test_run_refuses_cfactory_from_outside_the_snapshot` fails locally on the
   unchanged a89fbbd too.
   Skills: none

## Tests

`python -m pytest -q -o "pythonpath=apps/backend tests" tests/test_card_*.py tests/test_cards_api.py tests/test_adapters.py tests/test_tfactory_*.py tests/test_progress.py tests/test_visibility.py tests/test_dispatch_receipt.py`
passes, except the one lifecycle test named in step 3. `ruff check` and
`ruff format --check` pass on `apps/backend/cfactory`.

## Rollback

Revert the commits. Nothing is stored or migrated.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_card_poll_shared_id.py` with the code of dev → 9 failed, 6 passed
- 1: d512bea0bb
- 1: `pytest` on the card, adapter, TFactory, progress, visibility and receipt tests → 582 passed, 4 failed before step 3, 1 after it; that one also fails on dev on this machine
- 2: docs/guides/planning-board.md
- 3: f58eccf4a4
- 3: `factory verify run model-cfactory-card-lifecycle` → holds
- O1: `pytest tests/test_card_poll_shared_id.py` → 15 passed
- O2: `pytest tests/test_card_poll_shared_id.py` → 15 passed
- O3: `pytest tests/test_card_poll_shared_id.py` → 15 passed
- O4: `pytest tests/test_card_poll_shared_id.py` → 15 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 low plan/2026-12-24-694-shared-tfactory-id.md:67-68: "skip when the project's claimants plus the no-project claimants are more than one" is ambiguous between set union (` => fixed (f03bfc330c)
- agy-plan r1 F2 low spec/2026-12-24-694-shared-tfactory-id.md:45-50: Risks bullet 4 documents that a `failed` send (no `dispatched_at`, no `upstream_project`) claims nothing once it move => fixed (f03bfc330c)
- agy-plan r1 F3 low plan/2026-12-24-694-shared-tfactory-id.md:50: Row 4 of `## Done when` ("A card that sent nothing blocks nobody") has no `O<n>` id and no matching bullet in `intent/20 => fixed (f03bfc330c)
- agy-plan r1 F4 low intent/2026-12-24-694-shared-tfactory-id.md:35: Constraint 2 ("Work items must still name no project when the listing is ambiguous (#672)") and Spec Design #1 ("`list => fixed (f03bfc330c)
- agy-diff r1: 1 finding
- agy-diff r1 F1 low: step 1 still says 8 failed, 6 passed; the file now has 15 cases and 9 fail on dev => rejected: the approved plan stays as it was, the Evidence has the right numbers

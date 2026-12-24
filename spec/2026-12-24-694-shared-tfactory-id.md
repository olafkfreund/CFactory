---
status: approved
issue: 694
intent: intent/2026-12-24-694-shared-tfactory-id.md
---

# Spec: match a polled TFactory result by its project (CFactory#694)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

1. `AdapterItem` gets `listed_project`: the row's own project. The TFactory
   adapter sets it and never blanks it. `project_id` keeps the #672 blanking,
   and `listed_project` is not put into the work item.
2. `apply_polled` first keeps only the rows whose `listed_project` is the
   entry's `upstream_project`, then requires exactly one. An entry with no
   recorded project is skipped, as today.
3. A claim on an id is per project for TFactory. A claim with no recorded
   project counts against every project.
4. Claimants are card stages (tenant, card key, stage), so one card's own
   attempts never block it.
5. Earlier attempts in `history` that were dispatched claim their (id, project)
   too. Without this, rule 3 would let a card take a row that another card was
   also sent for, which today's project-blind count prevents.

6. A test stage that was never sent claims nothing: queued, or stopped while
   queued, with no `claimed_at` and no `dispatched_at`. Keys are `FCT-n` per
   tenant, so such a card would otherwise block the same key in every tenant and
   project. It keeps its claim when an earlier attempt may have been sent without
   a record (claimed, or failed with no `dispatched_at`). Its dispatched history
   still claims.

Other services are unchanged.

## Alternatives rejected

- Stop blanking `project_id` in the adapter: work items would name one of two
  projects by chance, and a stop could reach the wrong task (#672).
- Only move the project filter up: rows of one work item stay blanked, so the
  result is still dropped (tried, three tests still fail).
- Keep claims project-blind: two cards in two projects still block each other.

## Risks

- A wrong match would put a verdict on the wrong card, across tenants. Guarded
  by rules 2, 3 and 5 and their tests.
- `history` keeps 5 attempts. An older attempt in another project claims
  nothing. Today's rule does not count history at all.
- A claimed or failed test stage with no recorded project still blocks other
  cards with the same id. This is kept: it is unclear whether TFactory got it.
- A failed send (for example a timeout after TFactory took the work), or a claim
  whose worker died before it recorded the send, has no `dispatched_at` and no
  project. Once it moves to `history` behind a sent
  attempt it claims nothing. Today the current entry claims the key in every
  project, so this is looser. Harm needs that card to have changed TFactory
  project, and another card with the same key in the old one. Counting these
  attempts would bring back the drop after any refused send.

## Verification

In `tests/test_card_poll_shared_id.py`:

- O1: `test_another_projects_same_id_does_not_drop_the_result`
- O2: `test_two_tenants_with_one_id_in_two_projects_each_get_their_own`
- O3: `test_a_row_two_cards_could_own_settles_neither`,
  `test_a_card_with_no_row_of_its_own_project_waits`,
  `test_an_earlier_attempt_elsewhere_still_claims_its_project`,
  `test_a_queued_test_that_may_have_been_sent_still_blocks`
- O4: `test_a_card_that_never_sent_its_test_does_not_block`
- No over-blocking: `test_a_card_that_never_sent_its_test_does_not_block`,
  `test_a_refused_earlier_send_claims_nothing`,
  `test_a_cards_own_earlier_attempts_do_not_block_it`

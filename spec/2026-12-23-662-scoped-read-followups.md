---
status: approved
issue: 662
intent: intent/2026-12-23-662-scoped-read-followups.md
---

# Spec: finish the scoped-read follow-ups (CFactory#662)

## Design

**Key check under the write lock (O1).** `CardStore.update_stage_runs` gets an
optional `correlation_key`. After it locks and re-reads the row, a card with
another key is returned unchanged and nothing is written. An event reaches four
writes and all use it:

- `_settle` (the run records). `apply_status` stops when the returned card has
  another key, so nothing is advanced and no status is mapped.
- `_advance`, the `blocked` write after a failed stage. It was a plain
  `update`.
- `_claim`, when the send is an advance. A refused claim sends nothing. The
  `run` button and stage actions pass no key.
- the final status write.

**A key set during a send.** The send cannot be taken back, so its run record
and `in_progress` are still written. The write is in `_send`, which
`dispatch_stage` and `dispatch_card` share. `update_stage_runs` sets
`correlation_key` only when the row it has locked holds none. So a re-key of a
keyed card stays, and so does a key set by hand during a card's first send.
`_send` answers with the key the card holds after the write, and the audit
record of the send takes it from that answer. A failed or superseded send
answers with no key, as before.

A card re-keyed after the settle keeps the settled run, which was true when it
was written, and gets no status from the old key.

A run left unsettled this way is the same as when the re-key lands just before
the event. The poll (#673) can still finish it where the run record has what the
poll needs.

**Thread pool (O2).** `mcp.py` names the tools that go through
`run_in_threadpool` in `_THREADED_NAMES`: the investigation and notes tools as
before, plus roll-ups and anomalies. Catalog reads already go there.

## Alternatives rejected

- Re-run `_card_for_event` under the lock: it reads many cards, and `mutate`
  must not call the store while the transaction holds the lock.
- Compare the whole card snapshot (`update(expected=)`): any unrelated edit
  would drop the event, which is not sent again.
- Move every MCP tool to the thread pool: wider than the issue.

## Risks

- The check covers this card's key only. It does not re-judge another card that
  starts to claim the same key in the same moment.
- Known limit, not part of this issue: a write can hit another tenant's card with
  the same `card_key` (CFactory#684).
- `card_intake.py` and `cards.py` are covered by the card lifecycle model, so
  its evidence goes stale and must be recorded again. No lifecycle rule changes.

## Verification

All in `tests/test_scoped_reads.py`.

- Settle: `test_a_card_re_keyed_before_the_settle_is_left_alone`.
- `_advance`'s `blocked` write:
  `test_a_re_keyed_card_is_not_blocked_for_a_failed_stage`. It calls `_advance`
  alone, so no later status write can hide the result.
- Final status write: `test_a_re_keyed_card_gets_no_final_status`.
- No next stage: `test_a_re_keyed_card_gets_no_next_stage` (queued stage behind
  a running one) and `test_a_re_key_stops_a_sequence_with_nothing_to_settle`.
- Send: `test_a_re_key_during_the_send_is_not_undone` (keyed card) and
  `test_a_key_set_by_hand_during_a_first_send_is_kept` (card with no key). Both
  check the answer and the audit record.
- O2: `test_aggregate_tools_run_off_the_event_loop`: the computing function
  finds no running event loop.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23:

- The send sets `correlation_key` only when the row has none, checked under the
  row lock.
- The answer and the audit record of a send use the key the card has after the
  write.
- `_advance`'s `blocked` write and the final status write each have their own
  test.
- CFactory#684 is a known limit, not part of this work.

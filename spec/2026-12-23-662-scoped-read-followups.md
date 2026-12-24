---
status: draft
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

**A re-key during the send.** The send cannot be taken back, so its run record
and `in_progress` are still written. The dispatch write now sets the key only on
a card that had none when it was claimed, so the new key stays. This also covers
the `run` button, which shares the write.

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
- `card_intake.py` and `cards.py` are covered by the card lifecycle model, so
  its evidence goes stale and must be recorded again. No lifecycle rule changes.

## Verification

- O1: `test_a_card_re_keyed_during_write_back_is_left_alone` (failed event, the
  re-key before the settle and before the status writes),
  `test_a_re_keyed_card_gets_no_next_stage` (passed event with a queued stage,
  the re-key before the settle, the advance and the claim) and
  `test_a_re_key_during_the_send_is_not_undone`.
- O2: `test_aggregate_tools_run_off_the_event_loop`: the computing function
  finds no running event loop.

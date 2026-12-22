---
status: approved
issue: 643
intent: intent/2026-12-12-643-stop-audit-follows-outcome.md
---

# Spec: a stop confirmed by "not running" is not audited as failed

## Design

In `stop_card_stage` (`apps/backend/cfactory/card_ops.py`, about line 919), the pending audit entry is completed with:

```python
ok=bool(relay and relay.get("ok")),
```

Change it to:

```python
ok=bool(relay and relay.get("ok")) or result["outcome"] == "stopped",
```

`result["outcome"]` is what `stop_stage` returns and what the caller is told: `stopped` when the stage record is `stopped` after the relay, else `stop_accepted`. The status code is unchanged (`int(relay.get("status_code", 0)) if relay else 0`), so a "not running" entry reads `(404, True)`.

The outcome is also `stopped` when a completion event settled the attempt while the relay was out, whatever the relay answered. Such an entry then reads `ok=True` with the relay's own status code. That is the rule of #643: `ok` says whether the stop took effect, the status code says what the upstream answered.

## Alternatives rejected

- Rewriting the status code to 200 for a confirmed "not running": the entry would no longer record the upstream's answer.
- Passing only the "not running" case (`reason == "upstream_not_running"` and stopped): a second rule for the same question; the outcome already answers it.

## Risks

- A reader that treated `ok=True` as "the upstream answered 2xx" now sees `ok=True` with a 404. The status code is in the same entry.
- None for the audit chain: `finish_stop` signs the relay result separately and does not change the entry's chain link.

## Verification

- O1: a new test in `tests/test_card_stage_actions.py` stops a code stage whose upstream answers 404 "not running", asserts the outcome is `stopped`, and asserts the `stop_card_stage` audit entry is `(status_code, ok) == (404, True)` and `audit.verify() == []`. It fails before the change.
- O2: a new test in the same file stops a code stage whose upstream answers 500, asserts the outcome is `stop_accepted`, and asserts the entry is `(500, False)`. The existing `test_an_unsent_stop_is_not_audited_as_succeeded` (`(0, False)`) passes unchanged.

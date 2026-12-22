---
status: approved
issue: 640
intent: intent/2026-12-12-640-stop-audit-unsent.md
---

# Spec: a stop that sends nothing upstream is not audited as succeeded

## Design

In `stop_card_stage` (`apps/backend/cfactory/card_ops.py`, about line 919), the pending audit entry is completed with:

```python
ok=bool(relay is None or relay.get("ok")),
```

`relay` is the upstream answer, or `None` when `stop_stage` sent nothing. Change it to:

```python
ok=bool(relay and relay.get("ok")),
```

This line runs only when `pending_audit_id` is set, which is only when the reservation did not already stop the stage. A stage stopped before dispatch records `ok=True` at reservation and never reaches it, so "nothing sent" here always means "not stopped".

The status code stays 0 for an unsent relay (`int(relay.get("status_code", 0)) if relay else 0`), which is already what the code writes.

## Alternatives rejected

- Skipping `finish_stop` when nothing was sent: the entry would stay pending for good, which reads as "result unknown" rather than "not sent".
- A new audit field for the reason (`upstream_stop_unsupported` and so on): a schema change for a one-line truthfulness fix; the caller already gets the reason.

## Risks

- A reader that counted these entries as successful stops sees them as failed. That is the correction.
- None for the audit chain: `finish_stop` signs the relay result separately and does not change the entry's chain link.

## Verification

- O1: a new test in `tests/test_card_stage_actions.py` stops a plan stage, asserts nothing was sent upstream and the stage is `stopping`, and asserts the `stop_card_stage` audit entry is `(status_code, ok) == (0, False)` and `audit.verify() == []`. It fails before the change.
- O2: the existing `test_stop_audit_is_committed_with_the_reservation_and_completed_in_place` (confirmed relay, `(200, True)`) and the stop tests in the same file pass unchanged.

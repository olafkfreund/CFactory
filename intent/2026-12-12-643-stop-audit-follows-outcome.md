---
status: approved
issue: 643
author: olafkfreund
---

# Intent: a stop confirmed by "not running" is not audited as failed

## Problem

Stopping a stage run (`stop_card_stage` in `apps/backend/cfactory/card_ops.py`) completes its pending audit entry with the result of the upstream stop request. When the upstream answers 404 "not running" for a code stage, the stop is confirmed: the stage is recorded `stopped` and the caller gets `outcome: "stopped"`. The audit entry is still completed with `ok=False`, so the trail says a confirmed stop failed.

Found in a bug hunt and confirmed with a failing test against `dev` at e01d550. The diff review of #640 saw the same case and left it; the decision in #643 is that `ok` follows the outcome.

## Proposed outcome

- **O1.** A stop whose outcome is `stopped` is audited `ok=True`, and the entry keeps the upstream's status code (404 for "not running").
- **O2.** A stop the upstream does not confirm (outcome `stop_accepted`) is audited `ok=False`, as today.

## Affected users and systems

People and tools that read the CFactory audit trail (`/api/audit`, `/api/activity`).

## Constraints

- The audit chain must still verify: only the signed relay result of the pending entry changes.
- The stop's answer to the caller (`outcome`, `reason`) does not change.
- The status code in the entry stays the upstream's literal answer.

## Open questions

None.

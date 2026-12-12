---
status: approved
issue: 640
author: olafkfreund
---

# Intent: a stop that sends nothing upstream is not audited as succeeded

## Problem

Stopping a stage run (`stop_card_stage` in `apps/backend/cfactory/card_ops.py`) writes a pending audit entry with the reservation and completes it with the result of the upstream stop request (#621). When no request is sent at all, the entry is completed with `ok=True` and status 0. The audit trail then says the stop succeeded while the stage is still `stopping` and nothing was asked of the upstream.

No request is sent in three cases:

- a plan stage: PFactory has no stop route (`upstream_stop_unsupported`);
- an attempt with no upstream id (`no_upstream_id`);
- a reservation too old to send safely (`upstream_unconfirmed`).

Found in a bug hunt and confirmed with a failing test against `dev` at ebf1471.

## Proposed outcome

- **O1.** When a stop sends no upstream request and the stage is not stopped, its audit entry reads `ok=False` with status 0.
- **O2.** A stop the upstream confirms, and a stage stopped before dispatch, are audited as today (`ok=True`).

## Affected users and systems

People and tools that read the CFactory audit trail (`/api/audit`, `/api/activity`).

## Constraints

- The audit chain must still verify: only the signed relay result of the pending entry changes.
- The stop's answer to the caller (`outcome`, `reason`) does not change.

## Open questions

None.

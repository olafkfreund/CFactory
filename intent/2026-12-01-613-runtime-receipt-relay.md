---
status: approved
issue: 613
author: olafkfreund
---

# Intent — Preserve execution identity in CFactory receipts

## Problem

The Factory acceptance pilot cannot compare a shared role when the provider or model that actually ran it is missing. CFactory's typed receipt path must preserve the new optional producer evidence so the campaign can retrieve it in the scoped work-item timeline. [Factory campaign evidence](https://github.com/olafkfreund/Factory/issues/3882#issuecomment-7306466801)

## Proposed outcome

An enriched terminal receipt preserves its reported execution roles, providers, models, and unrun states through ingestion, persistence, and readback. The Factory pilot can retrieve it with its original receipt scope. Legacy receipts continue to work.

## Affected users and systems

CFactory completion event ingestion, storage and timeline readers, and Factory acceptance pilot operators.

## Constraints

Use the published Factory contract as the source for vendored types. Preserve correlation, existing cost and usage rollups, and event idempotency. Relay only producer-reported identities. Keep secrets and raw provider diagnostics out of receipts. Implementation depends on the canonical hub contract being available.

## Open questions

None.

---
status: draft
issue: 613
spec: spec/2026-12-01-613-runtime-receipt-relay.md
coders:
  1: codex # Re-vendor the canonical contract and verify its published pin.
  2: codex # Preserve the typed runtime field through the existing ingest and timeline.
reviewers:
  - claude # Review compatibility, vendor sequencing, and persistence verification.
  - claude # Review the implementation independently of the Codex worker.
files:
  - intent/2026-12-01-613-runtime-receipt-relay.md
  - spec/2026-12-01-613-runtime-receipt-relay.md
  - plan/2026-12-01-613-runtime-receipt-relay.md
  - apps/backend/cfactory/_contracts/__init__.py
  - apps/backend/cfactory/_contracts/factory_contracts/__init__.py
  - apps/backend/cfactory/models.py
  - tests/test_factory_contracts_drift.py
  - tests/test_event_ingest_idempotency.py
  - .github/workflows/code-quality.yml
dependencies: []
---

# Plan — Preserve runtime identity in CFactory completion receipts

CFactory retains the optional runtime list from the canonical completion envelope. Executed entries carry a role, provider and model. Unrun entries carry only role and status. Keep the enclosing event scope, producer values, order and distinct identities. Preserve old receipts, deduplication, validation, and existing usage and cost rollups. No new endpoint, table, or derived provider identity.

## Steps

1. **Verify and re-vendor the published contract.** Wait for [Factory #3976](https://github.com/olafkfreund/Factory/pull/3976) to merge. In the Factory checkout fetch `origin main`, record the merged commit as `HUB_SHA`, run `git merge-base --is-ancestor "$HUB_SHA" origin/main`, and inspect the generated module there for `RuntimeEntry` and `CompletionEvent.runtime`. In CFactory copy `shared/factory-contracts/python/factory_contracts/__init__.py` at that SHA byte-for-byte into `apps/backend/cfactory/_contracts/factory_contracts/__init__.py`. Update the source header in `apps/backend/cfactory/_contracts/__init__.py:8`, the hub SHA and SHA-256 in `tests/test_factory_contracts_drift.py`, and `CONTRACTS_PIN_SHA` in `.github/workflows/code-quality.yml:170`. Compare with `git -C "$FACTORY_CHECKOUT" show "$HUB_SHA:shared/factory-contracts/python/factory_contracts/__init__.py" | cmp - apps/backend/cfactory/_contracts/factory_contracts/__init__.py` and run the drift test below. The workflow change is the existing source pin, with no new package or workflow action.
2. **Expose the typed field on the existing path.** In `apps/backend/cfactory/models.py:216`, declare the optional-at-ingress `runtime` list using the generated `RuntimeEntry` and the canonical list bound. Mirror the canonical omission/default semantics. Keep it on `CompletionEvent`. The authenticated route at `routes_events.py:36` and existing `store.py:396,526` typed timeline round-trip already serialize the envelope and should require no edits. Extend `tests/test_event_ingest_idempotency.py` with an authenticated HTTP example containing an executed identity, a second distinct identity and an unrun role. Assert scoped timeline readback preserves all entries and order, event ID, service, task or spec ID, correlation key and source SHA. Re-deliver the same ID and assert one retained event and unchanged usage and cost rollups. Exercise legacy omission, and verify malformed entries return the established validation response without mutating the timeline. Run the event-ingest and store tests below. If the existing persistence path loses the field, show the failing check and return for scope review before editing other paths.
3. **Prepare publication.** Run the local offline checks and compare the PR with the declared paths. Open a PR to `dev` linking the artifacts with `Closes #613`. The relay must be available before producers send enriched events. This plan does not authorize production traffic or deployment.

## Tests

- With the CFactory backend environment, run `python -m pytest -q tests/test_factory_contracts_drift.py tests/test_event_ingest_idempotency.py tests/test_store.py`. The checksum test must pass even when the sibling-checkout test skips. Use the exact published-SHA byte comparison in Step 1 regardless.
- With Ruff 0.15.17 and mypy 1.20.1, run `ruff format --check apps/backend/cfactory/models.py tests/test_event_ingest_idempotency.py tests/test_factory_contracts_drift.py`, `python3 scripts/ratchet_lint.py --base origin/dev --package apps/backend/cfactory --package scripts`, and the same command with `--tool mypy`. Run `git diff --check origin/dev...HEAD` and review `git diff --name-only origin/dev...HEAD` against `files:`. CI must pass the pinned contract drift check.

## Rollback

Stop producer publication first if it has started. Revert the typed-field and vendoring commit with its pin and checksum updates. Preserve stored events and prior usage totals.

## Deviations

None yet.

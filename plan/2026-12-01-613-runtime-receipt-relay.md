---
status: approved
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
  - apps/frontend-web/src/api-contract.json # Regenerate the captured API responses.
  - tests/test_factory_contracts_drift.py
  - tests/test_token_gated_api.py
  - .github/workflows/code-quality.yml
dependencies:
  - .github/workflows/code-quality.yml # Bump the existing Factory contract pin after #3976 merges.
---

# Plan — Preserve runtime identity in CFactory completion receipts

CFactory retains the optional runtime list from the canonical completion envelope. Executed entries carry a role, provider and model. Unrun entries carry only role and status. Keep the enclosing event scope, producer values, order and distinct identities. Preserve old receipts, deduplication, validation, and existing usage and cost rollups. No new endpoint, table, or derived provider identity.

## Steps

1. **Verify and re-vendor the published contract.** Wait for [Factory #3976](https://github.com/olafkfreund/Factory/pull/3976) to merge. In the Factory checkout fetch `origin main`, record the merged commit as `HUB_SHA`, run `git merge-base --is-ancestor "$HUB_SHA" origin/main`, and inspect the generated module there for `RuntimeEntry` and `CompletionEvent.runtime`. In CFactory copy `shared/factory-contracts/python/factory_contracts/__init__.py` at that SHA byte-for-byte into `apps/backend/cfactory/_contracts/factory_contracts/__init__.py`. Update the source header in `apps/backend/cfactory/_contracts/__init__.py:8`, the hub SHA and SHA-256 in `tests/test_factory_contracts_drift.py`, and `CONTRACTS_PIN_SHA` in `.github/workflows/code-quality.yml:170`. Compare with `git -C "$FACTORY_CHECKOUT" show "$HUB_SHA:shared/factory-contracts/python/factory_contracts/__init__.py" | cmp - apps/backend/cfactory/_contracts/factory_contracts/__init__.py` and run the drift test below. The workflow change is the existing source pin, with no new package or workflow action.
2. **Expose the typed field on the existing path.** In `apps/backend/cfactory/models.py:216`, declare the optional-at-ingress `runtime` list using the generated `RuntimeEntry` and the canonical list bound. Mirror the canonical default. Accept legacy omission without changing legacy fields or usage. Declare an optional `source_sha` string on the CFactory envelope so the supplied source revision survives validation. The current local model omits this field and drops it. Do not infer a revision when absent. Keep it on `CompletionEvent`. The authenticated route at `routes_events.py:36` and existing `store.py:396,526` typed timeline round-trip already serialize the envelope and should require no edits. Extend `tests/test_token_gated_api.py:181` using its enforce-mode and fake write-key helpers. Post an authenticated event containing an executed identity, a second distinct identity and an unrun role, then GET the scoped work item through the existing HTTP client. Assert scoped timeline readback preserves all entries and order, event ID, service, task or spec ID, correlation key and source SHA. Re-deliver the same ID and assert one retained event and unchanged usage and cost rollups. Assert legacy omission produces the same pre-existing fields and token/cost rollups, with an empty optional runtime list and no source revision. Assert HTTP 422 for a list over the canonical limit, an unknown extra key, an executed entry missing provider or model, and an unrun entry carrying identity fields. For every rejection, prove the timeline and rollup are unchanged. Run the event-ingest and store tests below. If the existing persistence path loses the field, show the failing check and return for scope review before editing other paths.
3. **Prepare publication.** Regenerate `apps/frontend-web/src/api-contract.json` with `python scripts/dump_api_contract.py` and verify it with the same command followed by `--check`. Review the generated diff for receipt field additions. Run the local offline checks and compare the PR with the declared paths. Open a PR to `dev` linking the artifacts with `Closes #613`. The relay must be available before producers send enriched events. This plan does not authorize production traffic or deployment.

## Tests

- With the CFactory backend environment, run `python -m pytest -q tests/test_factory_contracts_drift.py tests/test_event_ingest_idempotency.py tests/test_store.py tests/test_token_gated_api.py tests/test_factory_contracts_consumption.py`. The checksum test must pass even when the sibling-checkout test skips. Use the exact published-SHA byte comparison in Step 1 regardless.
- With Ruff 0.15.17 and mypy 1.20.1, run `ruff format --check apps/backend/cfactory/models.py tests/test_token_gated_api.py tests/test_factory_contracts_drift.py`, `python3 scripts/ratchet_lint.py --base origin/dev --package apps/backend/cfactory --package scripts`, and the same command with `--tool mypy`. Run `git diff --check origin/dev...HEAD` and review `git diff --name-only origin/dev...HEAD` against `files:`. CI must pass the pinned contract drift check. If a generated-file ratchet fails, fix the issue at the Factory generator and re-vendor its new published bytes. Do not edit the vendored copy.

## Rollback

Stop producer publication first if it has started. Revert the typed-field and vendoring commit with its pin and checksum updates. Preserve stored events and prior usage totals. The old `CompletionEvent` is a Pydantic BaseModel without an extra-forbid setting, so it ignores the new keys. Before publication, exercise the enriched stored event against the pre-change model at `origin/dev` and confirm readback and usage still work after stripping the ignored fields.

## Draft review

Claude Opus found missing checks for malformed values, legacy rollups, and rollback readback. The plan now names those assertions and the dependency pin. Source inspection confirmed that the typed event path serializes events into the timeline and that the old model has no extra-forbid setting. It also found that the local envelope currently drops `source_sha`, so the plan adds that optional field for revision round-trip. The reviewer did not inspect source or execute tests.

## Deviations

The original plan omitted the generated API contract. Backend CI caught the stale fixture. The owner approved regenerating it in step 3. The generated diff adds only the receipt fields `runtime` and `source_sha`.

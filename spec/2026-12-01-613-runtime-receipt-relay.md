---
status: approved
issue: 613
intent: intent/2026-12-01-613-runtime-receipt-relay.md
---

# Spec — Preserve runtime identity in CFactory completion receipts

## Design

After the canonical contract lands in Factory, vendor its generated Python representation using the existing CFactory contract workflow. In `apps/backend/cfactory/models.py`, give the local `CompletionEvent` an optional-at-ingress `runtime` field using the canonical `RuntimeEntry` type and list limit. Retain the canonical distinction between executed entries with provider and model and unrun entries without either field. Old events may omit the field, and CFactory must accept them with the same usage and rollup behavior. The staged contract is [Factory PR #3976](https://github.com/olafkfreund/Factory/pull/3976).

Keep runtime evidence on the terminal event. The existing pipeline in `routes_events.py` and `store.py` already serializes the typed envelope into the JSON timeline and returns typed events to readers. Prove the typed field survives that path with its original correlation key, service, task or spec ID, and revision where supplied. Preserve producer values and list order, including distinct runtime identities, and keep existing event deduplication. Use the established validation response for malformed values and leave stored state intact when validation fails. No new endpoint, persistence table, or rollup inference is needed.

## Alternatives rejected

- Store runtime identity under the service usage aggregate. A single aggregate could merge phases or distinct verification specs and lose the evidence needed for comparisons.
- Infer the provider from model names. Model aliases and fallback can obscure the provider that served a phase.
- Accept arbitrary dictionaries and copy them into the timeline. Typed validation already supplies a small bounded shape and rejects extra or malformed evidence.

## Risks

Some older or partially rolled-out receipts will lack runtime evidence. The pilot keeps comparisons inconclusive in this case. Invalid optional evidence will be rejected by the typed ingress. Verify this through the existing request validation path and keep the relay available before producers ship.

## Verification

Test one enriched authenticated ingest through persistence and scoped work-item timeline readback. Confirm executed and unrun entries, distinct identities, event ID, correlation and revision round-trip. Re-deliver it and verify existing deduplication and token/cost totals. Verify a legacy event without runtime still ingests, and malformed runtime fails validation without mutating the timeline. Run the existing contract drift check against the published Factory package and the event-ingest and store tests.

---
status: approved
issue: 780
intent: intent/2027-01-01-780-signature-retry.md
---

# Spec: retry the signature reads

## Design

7 attempts, 10 s apart (60 s of waiting), then fail. Same design as the other three services.

- `.github/scripts/assert-signature-location.sh`: loop inside the script. An attempt passes only when `cosign tree` exits
  0 **and** names `sha256-<hex>.sig`, as today. Byte-identical to the other repositories.
- New `.github/scripts/retry-signature-check.sh <command...>`: runs the command until it succeeds, at most 7 times; the
  exit code of the last attempt is the result; no command is an error.
- `.github/workflows/deploy.yml:285`, inside the `for REF` loop: prefix `cosign verify` with the helper.

A wrong signature fails all 7 attempts, so it is reported about 60 s later and cannot pass: every attempt is the same
command on the same immutable digest.

## Alternatives rejected

- Retry only on "no signatures found": depends on cosign's wording.
- Assert the location first, then verify once: TFactory's run showed a good read followed by an empty one.
- A fixed `sleep` after signing: slows every run and still guesses.

## Risks

- A real failure takes up to 1 minute more per check and image.
- Known limit: `cosign verify-attestation` (deploy.yml, SBOM self-test) reads once and is not changed.
- The workflow only runs on `main`, so the wiring is proven by the next deploy.

## Verification

- O1, O2: `tests/test_signature_retry.py` with a fake `cosign` and `sleep` on PATH: late success, never appears, wrong
  signature, and that the workflow uses the helper.

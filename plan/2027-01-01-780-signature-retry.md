---
status: approved
issue: 780
spec: spec/2027-01-01-780-signature-retry.md
tiers:
  1: "heavy — deployment gate on image signatures"
reviewers:
  - codex (diff)
files:
  - .github/scripts/assert-signature-location.sh
  - .github/scripts/retry-signature-check.sh
  - .github/workflows/deploy.yml
  - tests/test_signature_retry.py
  - intent/2027-01-01-780-signature-retry.md
  - spec/2027-01-01-780-signature-retry.md
  - plan/2027-01-01-780-signature-retry.md
dependencies: []
---

# Plan: retry the signature reads

A new signature can show up a few seconds late. `cosign tree` (in the assert script) and `cosign verify` (deploy.yml)
try 7 times, 10 s apart, and are otherwise unchanged. A wrong signature still fails, about 60 s later.
`cosign verify-attestation` is not changed (known limit).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 late signature passes | late-success tests; first deploy on main | pre-merge |
| O2 missing or wrong signature fails | never-appears and wrong-signature tests | pre-merge |

## Steps

1. Test first, red: `tests/test_signature_retry.py` (temp dir with fake `cosign` and `sleep` first on PATH). Then:
   - `.github/scripts/assert-signature-location.sh`: copy the new file from the other repositories byte for byte.
   - `.github/scripts/retry-signature-check.sh` (new, mode 755): the same copy.
   - `.github/workflows/deploy.yml:285`: `./.github/scripts/retry-signature-check.sh cosign verify \`.
   Deps: none
   Traps: keep the `cosign verify` line's arguments and `SIGNER_IDENTITY` as they are; new scripts need the executable bit.
   Skills: none

## Post-merge

1. Watch the next deploy on main: both checks pass.

## Tests

`pytest tests/test_signature_retry.py tests/test_trivy_gates.py`, `ruff check` and `ruff format --check` on the new test.

## Rollback

Revert the merge commit.

## Deviations

- O1: the approved Done-when row also names the first deploy on main. That live part is post-merge; only the
  tests close O1 before the merge.

## Evidence

- 1 red: `pytest tests/test_signature_retry.py -q -n 8` → 9 failed, 1 passed before the change
- 1: `pytest tests/test_signature_retry.py tests/test_trivy_gates.py -q -n 8` → 18 passed
- 1: `shellcheck` on both scripts, `actionlint .github/workflows/deploy.yml` → no findings
- O1: `pytest tests/test_signature_retry.py -q -n 8` → late success passes (3rd and 7th read, 4th verify); tests only, the first deploy on main is post-merge
- O2: `pytest tests/test_signature_retry.py -q -n 8` → never appears, other digest and wrong signature fail after 7 attempts

## Review triage

- codex-diff r1: 1 finding
- codex-diff r1 F1 Done-when O1 mixes a pre-merge test with a live deploy => fixed (plan/2027-01-01-780-signature-retry.md)

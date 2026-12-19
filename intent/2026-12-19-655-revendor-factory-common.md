---
status: approved
issue: 655
author: olafkfreund
---

# Intent: re-vendor factory_common for Factory #4023 #4024 #4033

## Problem

`apps/backend/factory_common/` is a byte-for-byte copy of the Factory hub's `shared/factory-common/factory_common/`, pinned by `.hub-sha` to hub commit `b3844b8b224d1ec198afd7a77221eb67b45fe217` (#523, 2026-11-17). The hub has since fixed three faults in `secrets.py` that this copy still has:

- Factory#4023: `redact()` takes quadratic time on a long run of URL-scheme characters (about 10 seconds for 100,000 characters, measured on this copy).
- Factory#4024: a credential in a URL is not redacted when the scheme has an upper-case letter (`HTTPS://user:pw@host`).
- Factory#4033: only the `BEGIN` line of a private key is redacted, not the key body; a PGP `PRIVATE KEY BLOCK` is missed; many `BEGIN` lines with no `END` take quadratic time.

The hub also added a module, `org_context.py` (Factory#3866). The drift gate compares the whole module set, so the copy cannot move to a newer pin without it.

No CFactory module imports `factory_common.secrets` today, so nothing leaks now. The next caller would get the faulty table.

## Proposed outcome

- **O1.** Every `.py` file in `apps/backend/factory_common/` is byte-identical to the hub's at commit `a1a7707a3ea397d5602a682bb7bbe7822e5ff583`, and `.hub-sha` holds that commit.
- **O2.** The vendored `redact()` hides the password in `HTTPS://user:pw@host`, hides the body of a private key, and handles 100,000 scheme characters in under 2 seconds.
- **O3.** The existing users of the copy (`logsafe`, `url_safety`, `client_errors`) behave as before: their tests pass.

## Affected users and systems

- CFactory backend: `apps/backend/factory_common/` only. No deploy step and no configuration change.
- CI: the `factory_common drift` workflow.

## Constraints

- Copy from the hub, never edit the copy (`apps/backend/factory_common/README.md`, "Do not edit here").
- The pin must be a commit on hub `main` (`.github/scripts/assert-hub-pin-on-main.sh`).
- Vendor the whole directory: the gate fails on a partial module set.

## Open questions

None.

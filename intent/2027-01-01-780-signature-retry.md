---
status: approved
issue: 780
author: olafkfreund
---

# Intent: a signature that shows up late no longer stops a deploy

## Problem

The registry can show a new signature a few seconds late, and one good read does not mean the next one is good
(AIFactory#2642, TFactory#2044). `deploy.yml` runs `cosign verify` once per image and
`.github/scripts/assert-signature-location.sh` runs `cosign tree` once.

## Proposed outcome

- **O1.** A signature that appears within about a minute passes both kinds of check.
- **O2.** A signature that never appears, is at the wrong location, or is from the wrong identity still fails the run.

## Affected users and systems

CFactory's deploy workflow. No running service changes.

## Constraints

- The checks are as strict as today: same commands, same identity, same expected tag.
- `assert-signature-location.sh` stays byte-identical in AIFactory, TFactory, PFactory and CFactory.

## Open questions

None.

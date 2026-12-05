---
status: approved
issue: 585
author: olafkfreund
---

# Intent: Durable card description through MCP create/update and issue sync

## Problem

RFactory (olafkfreund/RFactory#28, slice 2) wants an approved create or update proposal to set a card's description. Today that description does not survive:

- The `cfactory_create_card` and `cfactory_update_card` MCP schemas do not offer `description`, although the REST models accept it.
- A new issue opened for a card carries only the board marker and the acceptance criteria, not the description.
- On a card that tracks an issue, the issue body wins on every sync, and sync runs before intake. A description written to the card is replaced by the issue body before any Factory reads it, and the caller is told the write succeeded.

So a caller can be answered "saved" for a brief that the factory never builds from.

## Proposed outcome

- Both MCP tools accept `description`.
- A new issue opened for a card contains the card's description.
- Changing the description of a card that tracks an issue changes the issue body, and only when the body is still the one the card last mirrored.
- When the body cannot be saved, the caller gets a conflict, the card is unchanged, and nothing is dispatched.
- The card returned by create or update shows the description that was actually saved.

## Affected users and systems

- CFactory backend: MCP board tools, REST card routes, issue sync, git provider clients (GitHub, GitLab).
- RFactory, and any agent or person who writes a card description over MCP or REST.
- Issues on the tenant's git host: CFactory becomes a second writer of the issue body, on request only.

## Constraints

- The git host stays the record of truth (RFC-0003). The board never overwrites a body it has not seen.
- REST and MCP behave the same (RFC-0019 section 3.3): one implementation in `card_ops`.
- Dispatch must never use a brief that differs from the issue body.
- Tenants without issue sync keep today's behaviour: the description is stored locally.
- No database migration if avoidable.
- The vendored provider code under `apps/backend/runners/github/` is drift-gated and must not be edited.
- Out of scope: CFactory#574 (project picker, status write-back) and CFactory#575.

## Open questions

None. The owner approved this wave unseen; the spec records the design choices (conflict instead of a partial outcome, body comparison instead of a stored watermark).

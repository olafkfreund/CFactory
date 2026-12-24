---
status: approved
issue: 665
author: olafkfreund
---

# Intent: the access limit counts from when the grants were read

## Problem

Under project grants, a removed role should stop live pushes and console frames
within 60 seconds. That limit is the lifetime of the grants cache. It is not
enforced where content is sent.

- The cache lifetime starts when the answer arrives, not when the read began.
- A push may be judged on grants cached almost 60 s ago and then take up to 60 s
  to filter a second time. The worst case is just under 120 s.
- The console gate keeps the item lookup for 5 s. A lookup that takes longer
  still authorises the frame it was made for.

Confirmed on `dev` at `6000ba3` with five failing tests on a fake clock.

## Proposed outcome

- **O1.** No live push is sent on grants read more than 60 s before the send.
- **O2.** No console frame is sent on grants older than 60 s, or on an
  item lookup older than 5 s.
- **O3.** The 60 s are counted from when the grants read began.

## Affected users and systems

People signed in to a tenant with a grants binding, on `/api/ws` and the agent
console socket. Key-only callers, org-unbound tenants and grants-off installs are
not affected.

## Constraints

- No new setting, dependency, table or service.
- Fail closed.
- #661 changes `ws.py` and the live push paths at the same time.

## Open questions

None. Settled in the spec.

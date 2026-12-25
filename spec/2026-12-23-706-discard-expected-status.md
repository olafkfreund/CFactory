---
status: approved
issue: 706
intent: intent/2026-12-23-706-discard-expected-status.md
---

# Spec: send expected_status with a plan discard

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

`_discard_plan` sends `expected_status` with the status it just read. A 2xx
stays `stopped`. Any other answer goes to a new helper, `_discard_refused`, in
`apps/backend/cfactory/card_intake.py`:

| PFactory answers | Stop result | `detail` |
| ---------------- | ----------- | -------- |
| 409, `detail.code: status_mismatch`, status `approved` or `emitted` | refused, `upstream_refused` | `the plan is already <status>; PFactory keeps it` |
| same, status `discarded` | stopped | none |
| same, any other status | refused, `upstream_refused` | `the plan is now <status>, not <read>; nothing was discarded, stop again` |
| 409, any other `detail` | refused, `upstream_refused` | the factory's text, as today |
| 422 with an error `type: extra_forbidden`, `loc: ["body", "expected_status"]` | refused, `upstream_refused` | PFactory is too old, nothing was discarded, update it and stop again |
| anything else, any other 422 too | `stop_accepted`, `upstream_unconfirmed` | as today |

PFactory's discard body forbids unknown fields, so a PFactory without #1271
answers exactly the `extra_forbidden` error above. A newer PFactory that rejects
the value answers another `type`, so the two are not confused.

`upstream_refused` is the right reason for the older PFactory: the run was not
stopped, the reservation is taken back, and `detail` reaches the board.

The rewritten `detail` replaces only the body of the relay. Its status code and
`steps` stay, so the audit shows the real call.

Lifecycle model, `plan` stage: the transitions do not change. A
`status_mismatch` of `discarded` takes `stopping` to `stopped`. The other new
refusals take `stopping` back to `dispatched`. A stage that was `stopping`
before the call stays `stopping`.

## Alternatives rejected

- Retry without the field on 422: discards in an unknown status.
- Ask PFactory for its version first: one more call, and no such contract.
- A new reason code for the older PFactory: a frontend change for one sentence
  that `detail` already carries.

## Risks

- Deployed before PFactory#1271, every plan stop is refused until PFactory is
  updated. A plan run is never marked (#700), so there is no other way to end the
  stage from CFactory. A PFactory completion still settles it (#704). Release
  order: PFactory first.
- On an older PFactory a session discarded by hand is also refused.

## Verification

`tests/test_card_stage_discard_status.py` answers in PFactory's shapes: the 409
object and the 422 list. A 422 of another type or on another field is not blamed
on an older PFactory. The existing 409 text case stays in
`tests/test_card_stage_rerun.py`.
